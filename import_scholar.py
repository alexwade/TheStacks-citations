#!/usr/bin/env python3
"""Import Google Scholar citation COUNTS from a Publish or Perish export.

Why this is not a harvest adapter
---------------------------------
Every other source yields edges: "work A cites work B". PoP yields one row per
*cited* work with a `Cites` total and no citing identifiers — the `DOI` column
is empty on every row, and the only pointer to the citing works is a
`CitesURL` Scholar page that blocks automated access.

So there is nothing to put in `edge`, and inventing rows there would fabricate
observations. The counts go to `source_count`, which exists for sources that
assert a number without naming the works behind it.

Matching
--------
PoP emits no DOI, so rows are tied to our DOIs two ways, in order:
  1. thestacks.org URL slug from ArticleURL  (exact, preferred)
  2. normalised title                        (fallback)
Rows matching neither are reported, not guessed at.

Usage:  python3 import_scholar.py [path/to/PoP_results.csv]
"""
import csv, json, os, re, sys, unicodedata
from datetime import date
from citations import connect, norm_doi

DEFAULT_CSV = "/Users/alexwade/Claude/projects/cite_compare/PoP_Google_Scholar_results.csv"
SOURCE = "google-scholar"

def norm_title(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("–", "-").replace("—", "-").replace("’", "'")
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

def slug(u):
    m = re.search(r"thestacks\.org/publications/([^/?#]+)", str(u or ""))
    if not m:
        m = re.search(r"arcadiascience\.com/pub/([^/?#]+)", str(u or ""))
    return m.group(1).lower() if m else ""

def main(path=DEFAULT_CSV):
    con = connect()

    # Build lookups from the DOIs we track. Titles come from `work` (enriched),
    # slugs from the DataCite `url` field.
    by_title, by_slug = {}, {}
    dc_files = ["datacite_records.json", "datacite_records_radial.json"]
    base = os.path.expanduser("~/Claude/projects/astera/openalex")
    for f in dc_files:
        p = os.path.join(base, f)
        if not os.path.exists(p):
            continue
        for r in json.load(open(p)):
            a = r["data"]["attributes"]
            d = norm_doi(r["data"]["id"])
            t = norm_title((a.get("titles") or [{}])[0].get("title"))
            if t: by_title.setdefault(t, d)
            s = slug(a.get("url"))
            if s: by_slug.setdefault(s, d)

    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    print(f"{len(rows)} rows in {os.path.basename(path)}\n")

    matched, unmatched, no_count = [], [], 0
    for r in rows:
        try:
            n = int((r.get("Cites") or "0").strip() or 0)
        except ValueError:
            n = 0
        s, t = slug(r.get("ArticleURL")), norm_title(r.get("Title"))
        doi, how = None, None
        if s and s in by_slug:
            doi, how = by_slug[s], "url-slug"
        elif t and t in by_title:
            doi, how = by_title[t], "title"
        if not doi:
            unmatched.append((r.get("Title", "")[:58], n))
            continue
        if n == 0:
            no_count += 1            # recorded anyway: a measured zero is a fact
        matched.append((doi, n, how, (r.get("QueryDate") or "")[:10]))

    today = date.today().isoformat()
    for doi, n, how, asof in matched:
        con.execute(
            "INSERT INTO source_count (cited_doi, source, count, as_of, method, matched_by, recorded) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(cited_doi, source) DO UPDATE SET "
            "count=excluded.count, as_of=excluded.as_of, matched_by=excluded.matched_by, "
            "recorded=excluded.recorded",
            (doi, SOURCE, n, asof, "publish-or-perish", how, today))
    con.commit()

    from collections import Counter
    byhow = Counter(h for _, _, h, _ in matched)
    print(f"matched   : {len(matched)}  ({dict(byhow)})")
    print(f"  of which reporting 0 citations: {no_count}")
    print(f"unmatched : {len(unmatched)}  (not Arcadia/Radial works)")
    for t, n in unmatched:
        print(f"    cites={n:<4} {t}")
    print(f"\ntotal Scholar citations recorded: {sum(n for _, n, _, _ in matched)}")
    con.close()

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CSV)
