#!/usr/bin/env python3
"""State of the Google Scholar pipeline — what is done, what is pending.

Publish or Perish is a desktop application and Google Scholar blocks automated
access, so both fetch steps are necessarily manual. This script is the
bookkeeping around them: it says exactly which PoP action is needed next and
for which DOI, and it reconciles what is on disk against what is in the store.

Two phases:

  A. BASE REFRESH — one PoP query over the whole corpus, giving a citation
     COUNT per publication. Tells us which works have citations worth chasing,
     and surfaces works added to seed_dois.txt since the last refresh.

  B. PER-WORK EXPORTS — for each work with a non-zero count, one PoP
     'Retrieve Citing Works' export giving the citing papers themselves.
     These become edges.

    python3 scholar_status.py              # what to do next
    python3 scholar_status.py --worklist   # rewrite SCHOLAR_WORKLIST.md
"""
import csv, json, os, re, sys
from citations import connect, norm_doi

HERE  = os.path.dirname(os.path.abspath(__file__))
DIR   = os.path.join(HERE, "scholar-citing")
SEED  = os.path.join(HERE, "seed_dois.txt")


def seed_dois():
    return [norm_doi(l.split("#")[0].strip())
            for l in open(SEED) if l.split("#")[0].strip()]


def exported_files():
    """Map DOI -> export path for CSVs already saved from PoP.

    Filenames may be the full DOI with '/' as '_' or just the suffix, so both
    are resolved against the seed list rather than assumed.
    """
    out = {}
    if not os.path.isdir(DIR):
        return out
    suffix = {d.split("/", 1)[-1]: d for d in seed_dois()}
    for fn in os.listdir(DIR):
        if not fn.endswith(".csv") or fn.endswith(".unmatched.csv"):
            continue
        stem = fn[:-4]
        doi = norm_doi(stem.replace("_", "/"))
        if doi not in suffix.values():
            doi = suffix.get(stem.lower(), "")
        if doi:
            out[doi] = os.path.join(DIR, fn)
    return out


def status():
    con = connect()
    seed = seed_dois()

    counts = {r[0]: r[1] for r in con.execute(
        "SELECT cited_doi, count FROM source_count WHERE source='google-scholar'")}
    imported = {r[0] for r in con.execute(
        "SELECT DISTINCT cited_doi FROM edge_source WHERE source='google-scholar'")}
    titles = {r[0]: (r[1] or "") for r in
              con.execute("SELECT doi, title FROM work WHERE title IS NOT NULL")}
    edges = {r[0]: r[1] for r in con.execute(
        "SELECT cited_doi, COUNT(*) FROM edge GROUP BY 1")}
    files = exported_files()

    no_count = [d for d in seed if d not in counts]
    cited    = [d for d in seed if counts.get(d, 0) > 0]
    pending  = [d for d in cited if d not in imported and d not in files]
    on_disk  = [d for d in cited if d in files and d not in imported]
    done     = [d for d in cited if d in imported]
    zero     = [d for d in seed if d in counts and counts[d] == 0]

    return dict(seed=seed, counts=counts, titles=titles, edges=edges, files=files,
                no_count=no_count, cited=cited, pending=pending,
                on_disk=on_disk, done=done, zero=zero)


def main():
    s = status()
    n = len(s["seed"])
    print("=" * 62)
    print("Google Scholar pipeline status")
    print("=" * 62)
    print(f"  seed DOIs                       {n:>5}")
    print(f"  with a Scholar count            {len(s['counts']):>5}")
    print(f"  no count yet (phase A needed)   {len(s['no_count']):>5}")
    print(f"  count is zero (nothing to do)   {len(s['zero']):>5}")
    print(f"  have citations                  {len(s['cited']):>5}")
    print(f"    already imported              {len(s['done']):>5}")
    print(f"    CSV on disk, not imported     {len(s['on_disk']):>5}")
    print(f"    no CSV yet (phase B needed)   {len(s['pending']):>5}")

    if s["no_count"]:
        print(f"\n--- PHASE A: base refresh needed for {len(s['no_count'])} DOI(s) ---")
        print("  In Publish or Perish, run a Google Scholar query:")
        print('      source:"The Stacks"')
        print("  Set Years to cover the newest publications, then:")
        print("      Edit > Check All,  File > Save As CSV")
        print("  Save anywhere and import with:")
        print("      python3 import_scholar.py <that-file.csv>")
        print("\n  These have never had a count:")
        for d in s["no_count"][:12]:
            print(f"      {d:<30} {s['titles'].get(d,'')[:40]}")
        if len(s["no_count"]) > 12:
            print(f"      ... and {len(s['no_count'])-12} more")

    if s["on_disk"]:
        print(f"\n--- READY TO IMPORT: {len(s['on_disk'])} CSV(s) on disk ---")
        for d in s["on_disk"]:
            print(f"      {os.path.basename(s['files'][d])}")
        print("  python3 import_scholar_edges.py   # imports everything in scholar-citing/")

    if s["pending"]:
        rank = sorted(s["pending"],
                      key=lambda d: (-(s["counts"].get(d, 0) - s["edges"].get(d, 0)),
                                     -s["counts"].get(d, 0)))
        print(f"\n--- PHASE B: {len(s['pending'])} work(s) still need a citing-works export ---")
        print("  For each: select the row in PoP, right-click >")
        print("  'Retrieve Citing Works in Publish or Perish', then Edit > Check All,")
        print("  File > Save As CSV into scholar-citing/<doi-suffix>.csv")
        print(f"\n  {'GS':>4} {'have':>5} {'gap':>5}  save as")
        for d in rank[:15]:
            gs, have = s["counts"].get(d, 0), s["edges"].get(d, 0)
            print(f"  {gs:>4} {have:>5} {gs-have:>5}  {d.split('/',1)[-1]}.csv"
                  f"   {s['titles'].get(d,'')[:32]}")
        if len(rank) > 15:
            print(f"  ... and {len(rank)-15} more")

    if not s["no_count"] and not s["pending"] and not s["on_disk"]:
        print("\n  Nothing pending — every seeded DOI has a count and every cited")
        print("  work has had its citing papers imported.")


def write_worklist():
    """Regenerate SCHOLAR_WORKLIST.md from current state."""
    s = status()
    rank = sorted(s["pending"],
                  key=lambda d: (-(s["counts"].get(d, 0) - s["edges"].get(d, 0)),
                                 -s["counts"].get(d, 0)))
    L = ["# Google Scholar citing-works worklist", "",
         f"{len(s['done'])} of {len(s['cited'])} cited works imported; "
         f"**{len(rank)} still need a PoP export**.", "",
         "Regenerate with `python3 scholar_status.py --worklist`.", "",
         "| GS | have | gap | save as | title |", "|---|---|---|---|---|"]
    for d in rank:
        gs, have = s["counts"].get(d, 0), s["edges"].get(d, 0)
        L.append(f"| {gs} | {have} | {gs-have} | `{d.split('/',1)[-1]}.csv` | "
                 f"{s['titles'].get(d,'')[:52]} |")
    open(os.path.join(HERE, "SCHOLAR_WORKLIST.md"), "w").write("\n".join(L) + "\n")
    print(f"wrote SCHOLAR_WORKLIST.md ({len(rank)} pending)")


if __name__ == "__main__":
    if "--worklist" in sys.argv:
        write_worklist()
    else:
        main()
