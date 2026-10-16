#!/usr/bin/env python3
"""Compare seed_dois.txt against what DataCite actually holds for our prefixes.

Does the mechanical half: query, diff, and flag each new DOI with the evidence
needed to judge it. It does NOT add anything on its own — a plain
diff-and-append would have added a record literally titled 'DO NOT CITE - TEST'
and a legacy-format DOI duplicating a work already tracked, which would have
split that work's citations across two ids.

    python3 check_seed.py            # report only
    python3 check_seed.py --apply    # add the DOIs classified 'new'

Excluded DOIs and the reason are recorded in seed_exclusions.txt so a later run
does not keep re-proposing the same ones.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from datetime import date

HERE  = os.path.dirname(os.path.abspath(__file__))
SEED  = os.path.join(HERE, "seed_dois.txt")
EXCL  = os.path.join(HERE, "seed_exclusions.txt")
PREFIXES = ("10.57844", "10.82153")
UA = {"User-Agent": "astera-seed-check/1.0 (mailto:alex.wade@astera.org)",
      "Accept": "application/vnd.api+json"}

# Titles that mark a record as not a real publication.
TEST_PATTERNS = [r"\bdo not cite\b", r"\btest\b.*\brecord\b", r"^test\b", r"\bdummy\b",
                 r"\bplaceholder\b", r"\bsandbox\b"]


def get(url):
    return json.loads(urllib.request.urlopen(
        urllib.request.Request(url, headers=UA), timeout=45).read())


def live_dois():
    out = {}
    for prefix in PREFIXES:
        page, got = 1, 0
        while True:
            d = get("https://api.datacite.org/dois?" + urllib.parse.urlencode(
                {"prefix": prefix, "page[size]": 500, "page[number]": page}))
            for r in d["data"]:
                a = r["attributes"]
                out[r["id"].lower()] = {
                    "title": ((a.get("titles") or [{}])[0].get("title") or "").strip(),
                    "year": a.get("publicationYear"),
                    "registered": (a.get("registered") or "")[:10],
                    "url": a.get("url") or "",
                    "state": a.get("state"),
                }
            got += len(d["data"])
            if got >= d["meta"]["total"] or not d["data"]:
                break
            page += 1
            time.sleep(0.3)
    return out


def read_list(path):
    if not os.path.exists(path):
        return {}
    out = {}
    for line in open(path):
        body = line.split("#")[0].strip()
        if body:
            out[body.lower()] = line.split("#", 1)[1].strip() if "#" in line else ""
    return out


def classify(doi, meta, seed_titles):
    """Label a DOI that is in DataCite but not in the seed list.

    Returns (label, reason). Labels:
      new               a real publication to track
      test-record       not a publication
      duplicate-title   another DOI we already track has the same title
      review            looks odd; a human should decide
    """
    title = (meta["title"] or "").strip()
    low = title.lower()

    if not title:
        return "review", "no title in the DataCite record"
    for pat in TEST_PATTERNS:
        if re.search(pat, low):
            return "test-record", f"title matches /{pat}/: {title!r}"

    norm = re.sub(r"[^a-z0-9]+", " ", low).strip()
    hit = seed_titles.get(norm)
    if hit:
        return "duplicate-title", f"same title as {hit}, already tracked"

    # Legacy ids look like 10.57844/<hex>.<hex>; current ones are arcadia-xxxx-xxxx
    suffix = doi.split("/", 1)[-1]
    if re.fullmatch(r"[0-9a-f]{6,}\.[0-9a-f]{6,}", suffix):
        return "review", "legacy-format identifier; check it is not an alias"

    if meta.get("state") and meta["state"] != "findable":
        return "review", f"DataCite state is {meta['state']!r}, not 'findable'"

    return "new", f"registered {meta['registered']}, {meta['year']}"


def main():
    apply_ = "--apply" in sys.argv
    seed = read_list(SEED)
    excl = read_list(EXCL)
    live = live_dois()

    print(f"seed_dois.txt     : {len(seed)}")
    print(f"live in DataCite  : {len(live)}")
    print(f"known exclusions  : {len(excl)}")

    # titles already tracked, for duplicate detection
    seed_titles = {}
    for d in seed:
        m = live.get(d)
        if m and m["title"]:
            seed_titles[re.sub(r"[^a-z0-9]+", " ", m["title"].lower()).strip()] = d

    missing = [d for d in live if d not in seed and d not in excl]
    removed = [d for d in seed if d not in live]

    buckets = {}
    for d in sorted(missing, key=lambda x: live[x]["registered"], reverse=True):
        label, reason = classify(d, live[d], seed_titles)
        buckets.setdefault(label, []).append((d, reason, live[d]))

    print(f"\nnot in seed and not previously excluded: {len(missing)}")
    for label in ("new", "review", "duplicate-title", "test-record"):
        items = buckets.get(label, [])
        if not items:
            continue
        print(f"\n  [{label}]  {len(items)}")
        for d, reason, m in items:
            print(f"     {d:<30} {m['title'][:50]}")
            print(f"     {'':<30} -> {reason}")

    if removed:
        print(f"\nin seed but no longer in DataCite: {len(removed)}")
        for d in removed:
            print(f"     {d}")

    if not apply_:
        print("\nreport only — re-run with --apply to append the 'new' DOIs.")
        return

    add = [d for d, _, _ in buckets.get("new", [])]
    if add:
        with open(SEED, "a") as f:
            for d in add:
                f.write(f"{d}\n")
        print(f"\nappended {len(add)} DOI(s) to seed_dois.txt")
    skip = [(d, lbl, r) for lbl in ("test-record", "duplicate-title")
            for d, r, _ in buckets.get(lbl, [])]
    if skip:
        with open(EXCL, "a") as f:
            for d, lbl, r in skip:
                f.write(f"{d}  # {lbl}: {r} [{date.today().isoformat()}]\n")
        print(f"recorded {len(skip)} exclusion(s) in seed_exclusions.txt")
    if buckets.get("review"):
        print(f"\n{len(buckets['review'])} DOI(s) need a human decision — not added, not excluded.")


if __name__ == "__main__":
    main()
