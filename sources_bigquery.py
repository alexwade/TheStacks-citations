#!/usr/bin/env python3
"""Data Citation Corpus adapter — queries the public CC0 release on BigQuery.

The corpus is published by Digital Science / Make Data Count via ORION-DBs, as
`ds-open-datasets.make_data_count.data_citations_latest` — one row per
(article, dataset) pair, 8.7M rows / ~700 MB, refreshed monthly:

    publication_doi | dataset_id | dataset_id_type | repository
                    | citation_type | release

`citation_type` is Primary (data generated for the citing article) / Secondary
(data reused) / Unclassified. We store it in source_ref, but the widget does
not filter on it — see FINDINGS.md on why Secondary is the reuse signal.

Note the column names: the citing article is `publication_doi`, not `doi`, and
the classification is `citation_type`, not `type`. An earlier draft of this
adapter assumed the shorter names and would have failed with an opaque bq
error, which is why --discover now prints the schema.

The public dataset *name* is not documented anywhere public, so it is
discovered rather than guessed:  `python3 sources_bigquery.py --discover`
lists candidate tables and writes the match to bq_table.txt.

Needs: brew install --cask google-cloud-sdk
       gcloud auth login
       BQ_BILLING_PROJECT=<your project id> in .env

The query is billed to BQ_BILLING_PROJECT, not to the public project hosting
the data. That is passed explicitly on every bq call rather than left to
`gcloud config set project`: ambient gcloud state is invisible at the call
site, shared with every other tool on the machine, and a wrong value bills a
project you did not intend without anything in this repo looking different.
BigQuery's 1 TB/month free tier covers this comfortably — the prefix filter
scans ~474 MB per query.
"""
import json, os, re, subprocess, sys

from config import env, require

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE_FILE = os.path.join(HERE, "bq_table.txt")
# Confirmed from the ORION-DBs catalogue entry (Dimensions Open Datasets):
# project ds-open-datasets, dataset make_data_count, US region, refreshed
# monthly from ds-make-data-count.public. Table name is still discovered
# rather than hard-coded — the release has been renamed between versions.
CANDIDATE_PROJECTS = ["ds-open-datasets"]
KNOWN_DATASETS = ["make_data_count"]
PREFIXES = ("10.57844", "10.82153")          # Arcadia, Radial

def _bq(args, timeout=180):
    """Run bq with the billing project pinned explicitly.

    --project_id is prepended as a global flag (bq requires globals before the
    subcommand). Discovery can run without it; anything that costs money
    cannot, which is what require() enforces at the call site.
    """
    proj = env("BQ_BILLING_PROJECT")
    pre = [f"--project_id={proj}"] if proj else []
    try:
        p = subprocess.run(["bq"] + pre + args, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "bq CLI not found — brew install --cask google-cloud-sdk"
    except subprocess.TimeoutExpired:
        return 124, "", "bq timed out"

def show_schema(fq):
    """Print a table's columns. The adapter's SQL assumes dataset_id/doi/type/
    release; if a release renames them the query fails with an opaque bq error,
    so the column list is worth seeing at discovery time."""
    # bq show wants project:dataset.table, not the all-dots form
    rc, out, err = _bq(["show", "--format=json", fq.replace(".", ":", 1)])
    if rc != 0:
        print(f"       (cannot read schema: {err.strip()[:100]})")
        return []
    try:
        fields = json.loads(out)["schema"]["fields"]
    except Exception:
        return []
    names = [f["name"] for f in fields]
    print(f"       columns: {', '.join(names)}")
    missing = [c for c in ("dataset_id", "publication_doi") if c not in names]
    if missing:
        print(f"       !! adapter expects {missing} — fetch() needs updating")
    return names


def discover():
    """Find the published data_citations table by listing the public project."""
    found = []
    # try the documented dataset directly before crawling the whole project
    for proj in CANDIDATE_PROJECTS:
        for ds in KNOWN_DATASETS:
            rc, out, _ = _bq(["ls", "--format=json", "--max_results=200", f"{proj}:{ds}"])
            if rc != 0:
                continue
            try:
                tables = [t["tableReference"]["tableId"] for t in json.loads(out or "[]")]
            except Exception:
                continue
            print(f"  {proj}:{ds} — {len(tables)} table(s): {', '.join(tables[:12])}")
            for t in tables:
                fq = f"{proj}.{ds}.{t}"
                found.append(fq)
                print(f"     candidate: {fq}")
                show_schema(fq)
    if found:
        if len(found) == 1:
            open(TABLE_FILE, "w").write(found[0] + "\n")
            print(f"\n  wrote {TABLE_FILE}: {found[0]}")
        else:
            print(f"\n  {len(found)} candidates — put the right one in {TABLE_FILE}")
        return found

    print("  documented dataset not reachable; crawling the project...")
    for proj in CANDIDATE_PROJECTS:
        rc, out, err = _bq(["ls", "--format=json", "--max_results=200", proj + ":"])
        if rc != 0:
            print(f"  cannot list {proj}: {err.strip()[:160]}")
            continue
        try:
            datasets = [d["datasetReference"]["datasetId"] for d in json.loads(out or "[]")]
        except Exception:
            datasets = []
        print(f"  {proj}: {len(datasets)} datasets — {', '.join(datasets[:12])}")
        for ds in datasets:
            rc, out2, _ = _bq(["ls", "--format=json", "--max_results=200", f"{proj}:{ds}"])
            if rc != 0:
                continue
            try:
                tables = [t["tableReference"]["tableId"] for t in json.loads(out2 or "[]")]
            except Exception:
                continue
            for t in tables:
                if "data_citation" in t.lower() or "citation" in t.lower():
                    fq = f"{proj}.{ds}.{t}"
                    found.append(fq)
                    print(f"     candidate: {fq}")
    if len(found) == 1:
        open(TABLE_FILE, "w").write(found[0] + "\n")
        print(f"\n  wrote {TABLE_FILE}: {found[0]}")
    elif found:
        print(f"\n  {len(found)} candidates — put the right one in {TABLE_FILE}")
    else:
        print("\n  nothing found. The table may live outside these projects; "
              "check https://orion-dbs.community/ or set bq_table.txt by hand.")
    return found

def table():
    """BQ_TABLE in .env wins; bq_table.txt remains as a fallback so an existing
    checkout keeps working without an edit."""
    t = env("BQ_TABLE")
    if t:
        return t
    if os.path.exists(TABLE_FILE):
        t = open(TABLE_FILE).read().strip()
        if t and not t.startswith("#"):
            return t
    return None

def fetch(prefixes=PREFIXES, dry_run=False):
    """Return (cited, citing, source_ref) triples for our prefixes."""
    require("BQ_BILLING_PROJECT",
            "the GCP project id queries are billed to, e.g. asteraradial")
    tbl = table()
    if not tbl:
        raise RuntimeError(f"no table configured — set BQ_TABLE in .env or run "
                           f"`python3 {os.path.basename(__file__)} --discover`")
    where = " OR ".join(f'STARTS_WITH(LOWER(dataset_id), "{p}")' for p in prefixes)
    sql = f"""
        SELECT LOWER(dataset_id)      AS cited,
               LOWER(publication_doi) AS citing,
               citation_type,
               release
        FROM `{tbl}`
        WHERE ({where}) AND publication_doi IS NOT NULL
    """
    args = ["query", "--nouse_legacy_sql", "--format=json", "--max_rows=100000"]
    if dry_run:
        args.append("--dry_run")
    rc, out, err = _bq(args + [sql])
    if rc != 0:
        raise RuntimeError(f"bq query failed: {err.strip()[:400]}")
    if dry_run:
        print(out.strip() or err.strip())
        return []
    rows = json.loads(out or "[]")
    # source_ref carries the release and the Primary/Secondary label, so the
    # classification survives into the store even though `edge` has no column
    # for it — see README "Not done yet".
    return [(r["cited"], r["citing"],
             f'{r.get("release","")}:{r.get("citation_type","")}') for r in rows]

if __name__ == "__main__":
    if "--discover" in sys.argv:
        discover()
    elif "--dry-run" in sys.argv:
        fetch(dry_run=True)
    else:
        rows = fetch()
        print(f"{len(rows)} rows for prefixes {PREFIXES}")
        for r in rows[:10]:
            print("  ", r)
