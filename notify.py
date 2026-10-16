#!/usr/bin/env python3
"""Post a harvest summary to Slack.

Slack is reached through an Incoming Webhook, not a bot token: the webhook is
bound to one channel at creation, so a leaked or misused URL can only write to
that channel, and it needs no OAuth scopes, no app install, and no token
refresh. For a one-way status post that is the smallest workable permission.

Configuration — create the webhook at https://api.slack.com/messaging/webhooks
in the Astera workspace, then put the URL in .env (which is gitignored):

    SLACK_WEBHOOK_URL=https://hooks.slack.com/services/T000/B000/xxxx
    SLACK_ENABLED=1            # set to 0 to mute without removing the URL

With no URL configured this prints the message instead of sending it, so the
harvest never fails because of notification plumbing — and so the format can be
reviewed before anything reaches a channel.

    python3 notify.py              # preview the current summary
    python3 notify.py --send       # post it
"""
import json, os, sys, urllib.error, urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
API_SOURCES = ["openalex", "opencitations", "europepmc", "datacite-events",
               "data-citation-corpus"]


def load_env(path=None):
    """Minimal .env reader — avoids a python-dotenv dependency for two keys."""
    env = {}
    path = path or os.path.join(HERE, ".env")
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    # a real environment variable wins over the file
    for k in ("SLACK_WEBHOOK_URL", "SLACK_ENABLED"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def summary_rows(con, only=None):
    """Latest run per source, plus the stored-claim count.

    `only` limits the table to the sources touched by this invocation; without
    it every source is listed, which is what makes a single-source run still
    show how stale the others are.
    """
    rows = []
    for src in API_SOURCES:
        if only and src not in only:
            continue
        r = con.execute(
            "SELECT started, finished, edges_seen, edges_new FROM harvest_run "
            "WHERE source=? ORDER BY started DESC LIMIT 1", (src,)).fetchone()
        claims = con.execute(
            "SELECT COUNT(*) FROM edge_source WHERE source=?", (src,)).fetchone()[0]
        rows.append({
            "source": src,
            "last_run": (r["started"] if r else None),
            "seen": (r["edges_seen"] if r else None),
            "new": (r["edges_new"] if r else None),
            "claims": claims,
        })
    return rows


def store_totals(con):
    raw = con.execute("SELECT COUNT(*) FROM edge").fetchone()[0]
    cl = {a: b for a, b in con.execute("SELECT doi, cluster_id FROM work_cluster")}
    pairs = {(cl.get(a, a), cl.get(b, b))
             for a, b in con.execute("SELECT cited_doi, citing_doi FROM edge")}
    return raw, len(pairs), len({p[0] for p in pairs})


def format_message(rows, totals, ran=None):
    """Slack mrkdwn. The table is a code block: Slack has no table markup, and
    a code block is the only way to keep columns aligned on both desktop and
    mobile."""
    raw, works, cited = totals
    width = max([len(r["source"]) for r in rows] + [6])
    head = f"{'source':<{width}}  {'last run':<16}  {'seen':>5}  {'new':>4}"
    lines = [head, "-" * len(head)]
    for r in rows:
        last = (r["last_run"] or "never")[:16].replace("T", " ")
        seen = "-" if r["seen"] is None else str(r["seen"])
        new = "-" if r["new"] is None else str(r["new"])
        lines.append(f"{r['source']:<{width}}  {last:<16}  {seen:>5}  {new:>4}")

    # Count only what THIS invocation found. Summing the `new` column across
    # every source would fold in yesterday's numbers -- a run of one source
    # that found nothing announced "3 new edges" because another source's last
    # run, a day earlier, had found 3.
    scope = set(ran) if ran else {r["source"] for r in rows}
    total_new = sum(r["new"] or 0 for r in rows
                    if r["source"] in scope and r["new"] is not None)
    ranlbl = ", ".join(ran) if ran else "all sources"
    headline = (f"*Data citations harvest* — ran `{ranlbl}`, "
                f"*{total_new}* new edge{'' if total_new == 1 else 's'}")
    body = ("```\n" + "\n".join(lines) + "\n```\n"
            f"store: {raw} raw edges → *{works}* citing works across {cited} cited works "
            f"(after version clustering)")
    return headline + "\n" + body


def post(text, env=None):
    """Returns (sent, detail). Never raises: a notification failure must not
    take down a harvest that already succeeded."""
    env = env if env is not None else load_env()
    url = env.get("SLACK_WEBHOOK_URL", "")
    if env.get("SLACK_ENABLED", "1") == "0":
        return False, "muted (SLACK_ENABLED=0)"
    if not url:
        return False, "no SLACK_WEBHOOK_URL configured"
    if not url.startswith("https://hooks.slack.com/"):
        return False, f"refusing to POST to a non-Slack host: {url.split('/')[2] if '//' in url else url}"
    req = urllib.request.Request(
        url, data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return (r.status == 200), f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read()[:120].decode('utf8', 'replace')}"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:120]}"


def notify_harvest(con, ran=None, send=True):
    """Called at the end of a harvest invocation."""
    text = format_message(summary_rows(con), store_totals(con), ran)
    if not send:
        print("\n--- Slack message (not sent) ---\n" + text)
        return False, "send disabled"
    ok, detail = post(text)
    if ok:
        print(f"\n  slack: posted ({detail})")
    else:
        print(f"\n  slack: NOT posted — {detail}")
        print("--- message that would have been sent ---\n" + text)
    return ok, detail


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    from citations import connect
    con = connect()
    text = format_message(summary_rows(con), store_totals(con))
    if "--send" in sys.argv:
        ok, detail = post(text)
        print(("posted" if ok else "NOT posted") + f" — {detail}")
        if not ok:
            print("\n" + text)
    else:
        print(text)
        print("\n(preview only — add --send to post)")
    con.close()
