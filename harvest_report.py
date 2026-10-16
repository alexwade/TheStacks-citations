#!/usr/bin/env python3
"""Health and delta report for the API-based citation sources.

Answers the two questions a scheduled poll has to answer:
  - is each source still working, or has it quietly gone silent?
  - what actually changed since last time?

A source returning zero is ambiguous: it can mean "nothing new" (fine) or
"the API changed / the key expired / the service is down" (not fine). The two
look identical in the output of harvest.py, so this compares against each
source's own history instead.

    python3 harvest_report.py            # health + what is stale
    python3 harvest_report.py --since 2026-10-08
"""
import os, sys
from datetime import datetime, timedelta

from citations import connect, is_own

# Sources harvested from an API. Google Scholar is excluded: it is manual, and
# its runs are driven by scholar_status.py.
API_SOURCES = ["openalex", "opencitations", "europepmc",
               "datacite-events", "data-citation-corpus"]
STALE_DAYS = 30


def main():
    con = connect()
    since = None
    if "--since" in sys.argv:
        since = sys.argv[sys.argv.index("--since") + 1]

    print("=" * 70)
    print("Citation source health")
    print("=" * 70)
    print(f"  {'source':<22} {'last run':<17} {'seen':>5} {'new':>5} {'total claims':>13}")
    print("  " + "-" * 66)

    now = datetime.now()
    warnings = []
    for src in API_SOURCES:
        row = con.execute(
            "SELECT started, edges_seen, edges_new FROM harvest_run "
            "WHERE source=? ORDER BY started DESC LIMIT 1", (src,)).fetchone()
        claims = con.execute(
            "SELECT COUNT(*) FROM edge_source WHERE source=?", (src,)).fetchone()[0]
        if not row:
            print(f"  {src:<22} {'never run':<17} {'-':>5} {'-':>5} {claims:>13}")
            warnings.append(f"{src}: never run")
            continue
        started = row["started"][:16]
        print(f"  {src:<22} {started:<17} {row['edges_seen']:>5} "
              f"{row['edges_new']:>5} {claims:>13}")
        try:
            age = (now - datetime.fromisoformat(row["started"])).days
            if age > STALE_DAYS:
                warnings.append(f"{src}: last run {age} days ago")
        except ValueError:
            pass
        # A source that has run but contributes nothing is worth a second look:
        # datacite-events reported 5 edges that were all non-DOI targets and
        # were later removed, so its stored contribution is zero.
        if claims == 0 and row["edges_seen"]:
            warnings.append(f"{src}: ran and reported {row['edges_seen']} edges "
                            f"but contributes 0 stored claims")

    # DOIs in the seed list that no API source has ever been asked about.
    seed = {l.split("#")[0].strip().lower()
            for l in open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "seed_dois.txt"))
            if l.split("#")[0].strip()}
    harvested = {r[0] for r in con.execute(
        "SELECT DISTINCT cited_doi FROM edge_source WHERE source IN "
        "(" + ",".join("?" * len(API_SOURCES)) + ")", API_SOURCES)}
    # a DOI with no edges is not necessarily unharvested — it may simply be
    # uncited. Use the last run time as the cutoff instead.
    last_api = con.execute(
        "SELECT MAX(started) FROM harvest_run WHERE source IN "
        "(" + ",".join("?" * len(API_SOURCES)) + ")", API_SOURCES).fetchone()[0]

    print(f"\n  seed DOIs                {len(seed):>5}")
    print(f"  last API harvest         {(last_api or 'never')[:16]}")
    if last_api:
        stale_days = (now - datetime.fromisoformat(last_api)).days
        print(f"  days since               {stale_days:>5}")

    if warnings:
        print("\n  WARNINGS")
        for w in warnings:
            print(f"    - {w}")

    if since:
        print(f"\n  edges first seen on or after {since}:")
        rows = con.execute(
            "SELECT e.cited_doi, e.citing_doi, e.first_seen, "
            "(SELECT GROUP_CONCAT(source,'+') FROM edge_source s "
            " WHERE s.cited_doi=e.cited_doi AND s.citing_doi=e.citing_doi) srcs "
            "FROM edge e WHERE e.first_seen >= ? ORDER BY e.first_seen", (since,)).fetchall()
        if not rows:
            print("    none")
        for r in rows[:40]:
            kind = "intra" if is_own(r["citing_doi"]) else "extra"
            print(f"    {r['first_seen']}  {kind:<5} {r['cited_doi'][8:]:<22} "
                  f"<- {r['citing_doi'][:34]:<36} [{r['srcs']}]")
        if len(rows) > 40:
            print(f"    ... and {len(rows)-40} more")

    tot = con.execute("SELECT COUNT(*) FROM edge").fetchone()[0]
    works = con.execute("SELECT COUNT(DISTINCT cited_doi) FROM edge").fetchone()[0]
    # Raw edges are observations; what the widget publishes is work-level,
    # after version clustering. Reporting only the raw number would overstate
    # the citation count by whatever the clustering collapses.
    cl = {r[0]: r[1] for r in con.execute("SELECT doi, cluster_id FROM work_cluster")}
    if cl:
        pairs = {(cl.get(a, a), cl.get(b, b))
                 for a, b in con.execute("SELECT cited_doi, citing_doi FROM edge")}
        cwork = len({p[0] for p in pairs})
        print(f"\n  store: {tot} raw edges across {works} cited DOIs")
        print(f"         {len(pairs)} citing works across {cwork} cited works "
              f"(after version clustering)")
        built = con.execute("SELECT MAX(built) FROM work_cluster").fetchone()[0]
        ncl = len({v for v in cl.values()})
        print(f"         {ncl} version cluster(s) covering {len(cl)} DOIs, built {built}")
    else:
        print(f"\n  store: {tot} edges across {works} cited works")
        print("         no version clustering built yet — run: python3 cluster.py")


if __name__ == "__main__":
    main()
