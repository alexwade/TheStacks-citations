#!/usr/bin/env python3
"""The citation bot: decide what is worth polling, poll it, publish, report.

Runs as plain Python from cron. It never invokes a model, so a week in which
nothing is due costs nothing at all -- the process starts, finds no source due,
and exits. Model tokens are spent only when you ask Claude to look at the
results (the `citation-poller` agent), not on the routine path.

## Order of work

1. SEED FIRST. `check_seed.py --apply` asks DataCite for publications our
   prefixes have registered since last time. Any harvester only looks for
   citations to DOIs in seed_dois.txt, so a missing publication is invisible
   rather than erroneous -- its citations are silently absent and the only
   symptom is a number that is quietly too low. Polling before seeding would
   search the old list and find, by construction, nothing new for the new work.

2. POLL WHAT IS DUE. Each source carries its own interval (source_schedule).

3. PUBLISH only if something changed -- re-cluster, re-export, rebuild graph.

4. REPORT to Slack only if a source actually ran.

## The adaptive rule

    found new edges  ->  interval *= CONTRACT   (toward min_days)
    found nothing    ->  interval *= EXPAND     (toward max_days)

Bounded at both ends on purpose. Without max_days a quiet source drifts toward
never, and "quiet for six months" is not "will never report again" -- citing
authors take months to discover a paper. Without min_days a productive source
would be polled daily for marginal gain.

New seed DOIs reset every source toward min_days: fresh material to search is
the one event that makes a previously-quiet source worth asking again, and
yield history collected before those DOIs existed does not describe it.

    python3 poller.py              # honour the schedule (cron entry point)
    python3 poller.py --status     # what is due, and why — no network
    python3 poller.py --poke       # run everything now, ignore the schedule
    python3 poller.py --dry-run    # decide and print, touch nothing
    python3 poller.py --skip data-citation-corpus,datacite-events
                                   # leave sources out of this run (CI has no BigQuery)
"""
import argparse, os, subprocess, sys
from datetime import date, datetime, timedelta

from citations import connect

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable or "python3"
SEED_FILE = os.path.join(HERE, "seed_dois.txt")


def seed_size():
    """Number of DOIs in the seed list, ignoring comments and blanks."""
    if not os.path.exists(SEED_FILE):
        return 0
    return sum(1 for l in open(SEED_FILE)
               if l.strip() and not l.lstrip().startswith("#"))

CONTRACT, EXPAND = 0.6, 1.6

# start, min, max — in days
DEFAULTS = {
    "openalex":             (7,  3,  28),
    "opencitations":        (7,  3,  28),
    "europepmc":            (7,  3,  28),
    # Paid per search (free plan: 250 a month). One run is ~8 searches plus
    # 1 per 20 new citing works, so weekly at most. 6 rather than 7 so the
    # weekly Action, whose start time wobbles, does not skip alternate weeks.
    "google-scholar-serpapi": (6, 6, 28),
    # Has never contributed a stored claim: every relation it reports points at
    # a non-DOI target. Starts slow and will expand to its max, which is the
    # correct outcome rather than a bug — it stays wired up because it costs
    # almost nothing and may begin carrying DOI-to-DOI relations.
    "datacite-events":      (14, 7,  56),
    # Updates in monthly batches, so polling it weekly asks the same question
    # four times for one possible answer.
    "data-citation-corpus": (30, 14, 90),
}
SEED_INTERVAL = (7, 7, 30)      # DataCite seed check


def run(cmd, timeout=3600):
    """Run a child script, returning (ok, combined output)."""
    try:
        p = subprocess.run([PY] + cmd, cwd=HERE, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode == 0, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"


def ensure_rows(con):
    """Create a row per source, backfilling from harvest_run on first use.

    Without the backfill a brand-new schedule calls every source due, and the
    first poller run would re-poll sources harvested hours earlier -- several
    thousand API requests to re-learn what the store already knows.
    """
    today = date.today().isoformat()
    for src, (start, lo, hi) in {**DEFAULTS, "_seed": SEED_INTERVAL}.items():
        con.execute(
            "INSERT OR IGNORE INTO source_schedule "
            "(source, interval_days, min_days, max_days, next_due, updated) "
            "VALUES (?,?,?,?,?,?)", (src, start, lo, hi, None, today))

    for r in con.execute("SELECT * FROM source_schedule WHERE last_run IS NULL"):
        src = r["source"]
        if src == "_seed":
            continue
        prev = con.execute("SELECT MAX(started) FROM harvest_run WHERE source=?",
                           (src,)).fetchone()[0]
        if not prev:
            continue
        nd = datetime.fromisoformat(prev) + timedelta(days=r["interval_days"])
        con.execute("UPDATE source_schedule SET last_run=?, next_due=?, updated=? "
                    "WHERE source=?", (prev, nd.isoformat(timespec="seconds"),
                                       today, src))
    con.commit()


def effective_last_run(con, row):
    """The later of the scheduler's own record and the actual harvest history.

    `harvest.py` run by hand does not touch source_schedule, so without this a
    source harvested manually an hour ago still looks due and gets polled
    again -- several thousand requests to re-learn what the store already
    knows. harvest_run is the ground truth for "when did this source last
    actually run"; the schedule only owns the interval.
    """
    mine = row["last_run"]
    if row["source"] == "_seed":
        return mine
    real = con.execute("SELECT MAX(started) FROM harvest_run WHERE source=?",
                       (row["source"],)).fetchone()[0]
    picks = [x for x in (mine, real) if x]
    return max(picks) if picks else None


def due(con, now=None):
    """Sources whose next poll has come round. Never run means due."""
    now = now or datetime.now()
    out = []
    for r in con.execute("SELECT * FROM source_schedule ORDER BY source"):
        last = effective_last_run(con, r)
        if last is None:
            out.append(r["source"])
            continue
        if datetime.fromisoformat(last) + timedelta(days=r["interval_days"]) <= now:
            out.append(r["source"])
    return out


def reschedule(con, source, found_new, reset=False):
    r = con.execute("SELECT * FROM source_schedule WHERE source=?", (source,)).fetchone()
    if not r:
        return None
    iv = r["interval_days"]
    if reset:
        iv = r["min_days"]
        empty = 0
    elif found_new:
        iv = max(r["min_days"], iv * CONTRACT)
        empty = 0
    else:
        iv = min(r["max_days"], iv * EXPAND)
        empty = (r["consecutive_empty"] or 0) + 1
    now = datetime.now()
    con.execute(
        "UPDATE source_schedule SET interval_days=?, last_run=?, next_due=?, "
        "consecutive_empty=?, total_runs=total_runs+1, total_new=total_new+?, "
        "updated=? WHERE source=?",
        (round(iv, 2), now.isoformat(timespec="seconds"),
         (now + timedelta(days=iv)).isoformat(timespec="seconds"),
         empty, int(found_new or 0), date.today().isoformat(), source))
    con.commit()
    return round(iv, 2)


def reset_all_to_min(con, note=""):
    """New seed DOIs: every source has fresh material to be asked about."""
    now = datetime.now()
    con.execute("UPDATE source_schedule SET interval_days=min_days, next_due=?, "
                "consecutive_empty=0, updated=? WHERE source != '_seed'",
                (now.isoformat(timespec="seconds"), date.today().isoformat()))
    con.commit()


def edge_count(con):
    return con.execute("SELECT COUNT(*) FROM edge").fetchone()[0]


def status(con):
    now = datetime.now()
    print(f"{'source':<22} {'every':>7} {'last run':<17} {'next due':<17} {'empty':>6} {'runs':>5} {'new':>5}")
    print("-" * 86)
    duenow = set(due(con, now))
    for r in con.execute("SELECT * FROM source_schedule ORDER BY source='_seed' DESC, source"):
        last = effective_last_run(con, r)
        nd = ((datetime.fromisoformat(last) + timedelta(days=r["interval_days"])
               ).isoformat(timespec="seconds") if last else None)
        mark = " DUE" if r["source"] in duenow else ""
        print(f"{r['source']:<22} {r['interval_days']:>5.1f}d "
              f"{(last or 'never')[:16]:<17} "
              f"{(nd or 'now')[:16]:<17} "
              f"{r['consecutive_empty']:>6} {r['total_runs']:>5} {r['total_new']:>5}{mark}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true", help="show the schedule, do nothing")
    ap.add_argument("--poke", action="store_true", help="run every source now")
    ap.add_argument("--dry-run", action="store_true", help="decide and print only")
    ap.add_argument("--no-slack", action="store_true")
    ap.add_argument("--no-seed", action="store_true", help="skip the DataCite seed check")
    ap.add_argument("--skip", default=os.environ.get("POLLER_SKIP", ""),
                    help="comma-separated sources to leave out of this run; their "
                         "schedule is untouched, so they stay due for a run that can reach them")
    args = ap.parse_args()

    con = connect()
    ensure_rows(con)

    if args.status:
        status(con)
        con.close()
        return

    started = datetime.now()
    before = edge_count(con)
    lines, seeded = [], 0

    # ---- 1. seed -----------------------------------------------------------
    seed_due = "_seed" in due(con) or args.poke
    if seed_due and not args.no_seed:
        if args.dry_run:
            lines.append("would run: check_seed.py --apply")
        else:
            # Count by measuring the seed file, not by scraping stdout.
            # Scraping got this wrong on 2026-10-27: check_seed.py printed
            # "appended 5 DOI(s) to seed_dois.txt" while the matcher looked for
            # lines starting "+ " or "added ", so 5 new publications were
            # recorded as a run that found nothing -- which expanded the seed
            # interval instead of contracting it AND skipped the reset that
            # makes every source go looking for citations to the new works.
            # The file length is the fact; the message is just prose.
            before_seed = seed_size()
            ok, out = run(["check_seed.py", "--apply"], timeout=1800)
            seeded = max(0, seed_size() - before_seed)
            # check_seed prints a summary; capture its tail for the report
            tail = [l for l in out.strip().splitlines() if l.strip()][-3:]
            lines.append("seed check: " + ("ok" if ok else "FAILED"))
            lines.extend("  " + t for t in tail)
            if not ok:
                lines.append("  (seed check failed — polling the existing list anyway)")
            reschedule(con, "_seed", seeded)
            if seeded:
                reset_all_to_min(con)
                lines.append(f"  {seeded} new DOI(s) seeded — all sources reset to min interval")
    else:
        lines.append("seed check: not due")

    # ---- 2. poll what is due ----------------------------------------------
    # Recomputed AFTER seeding on purpose: new DOIs reset every source to its
    # minimum interval, which can make sources due that were not a moment ago.
    skip = {x.strip() for x in args.skip.split(",") if x.strip()}
    pending = [s for s in (DEFAULTS if args.poke else due(con)) if s in DEFAULTS and s not in skip]
    if skip:
        lines.append("skipped this run: " + ", ".join(sorted(skip)))

    if args.dry_run:
        print("would poll:", ", ".join(pending) if pending else "(nothing due)")
        for l in lines:
            print(" ", l)
        con.close()
        return

    if not pending:
        # The seed check still ran and may have found publications; reporting
        # "nothing due" and dropping that would hide the one thing that
        # happened.
        print(f"poller run {started:%Y-%m-%d %H:%M} — no source due")
        for l in lines:
            print(" ", l)
        status(con)
        if seeded and not args.no_slack:
            from notify import format_message, summary_rows, store_totals, post
            text = format_message(summary_rows(con), store_totals(con), ["seed check"])
            ok, detail = post(text + "\n" + "\n".join(f"• {l}" for l in lines if l.strip()))
            print(f"\nslack: {'posted' if ok else 'NOT posted — ' + detail}")
        con.close()
        return

    ran = []
    for src in pending:
        n0 = edge_count(con)
        ok, out = run(["harvest.py", src, "--no-slack"], timeout=5400)
        n1 = edge_count(con)
        new = n1 - n0
        iv = reschedule(con, src, new)
        tail = next((l for l in out.splitlines() if "edges reported" in l), out.strip()[-120:])
        lines.append(f"{tail.strip()}   -> next in {iv}d")
        if not ok:
            lines.append(f"  {src}: harvest exited non-zero")
        ran.append(src)

    # ---- 3. publish only if something changed ------------------------------
    after = edge_count(con)
    if after != before:
        for step in (["enrich.py"], ["cluster.py"], ["export.py"], ["export_graph.py"]):
            ok, out = run(step, timeout=3600)
            if not ok:
                lines.append(f"  {step[0]} FAILED: {out.strip()[-160:]}")
        lines.append(f"store: {before} -> {after} raw edges")
    else:
        lines.append(f"store unchanged at {after} raw edges — nothing re-exported")

    # ---- 4. report ---------------------------------------------------------
    print(f"poller run {started:%Y-%m-%d %H:%M} ({(datetime.now()-started).seconds//60}m)")
    for l in lines:
        print(" ", l)
    status(con)

    if not args.no_slack and ran:
        from notify import format_message, summary_rows, store_totals, post
        text = format_message(summary_rows(con), store_totals(con), ran)
        extra = "\n".join(f"• {l}" for l in lines if l.strip())
        nxt = con.execute("SELECT source, next_due FROM source_schedule "
                          "WHERE source!='_seed' ORDER BY next_due LIMIT 1").fetchone()
        if nxt and nxt["next_due"]:
            extra += f"\n• next poll: {nxt['source']} on {nxt['next_due'][:10]}"
        ok, detail = post(text + "\n" + extra)
        print(f"\nslack: {'posted' if ok else 'NOT posted — ' + detail}")

    con.close()


if __name__ == "__main__":
    main()
