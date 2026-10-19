#!/usr/bin/env python3
"""Import per-work 'citing works' exports from Publish or Perish as edges.

Workflow this expects
---------------------
In PoP, for ONE cited work at a time:
  select the row -> right-click -> "Retrieve Citing Works in Publish or Perish"
  -> save results as CSV -> scholar-citing/<doi with / as _>.csv

One work at a time is not a preference: PoP merges and de-duplicates the citing
set across a multi-row selection and does not record which cited work each
citing paper belongs to. Selecting many works yields a bag of papers, not edges.
The cited side therefore comes from the FILENAME, which is why it matters.

DOI recovery
------------
Google Scholar rarely exposes DOIs — the DOI column is usually empty. Each
citing paper is therefore resolved against Crossref by title, and an edge is
written only when a confident match is found. Unmatched rows are reported and
written to <file>.unmatched.csv rather than dropped silently.

Edges from this path are recorded with source 'google-scholar' and a
source_ref of 'title-match' or 'doi-in-export', so their softer provenance
stays visible next to DOI-matched sources.

Usage:
    python3 import_scholar_edges.py                 # every csv in scholar-citing/
    python3 import_scholar_edges.py <file.csv>      # just one
    python3 import_scholar_edges.py --dry-run
"""
import csv, glob, json, os, re, sys, time, unicodedata, urllib.parse, urllib.request
from citations import connect, record_edges, log_run, norm_doi, is_own
from datetime import datetime

DIR = "scholar-citing"
UA = "astera-data-citations/1.0 (mailto:alex.wade@astera.org)"
MIN_SIM = 0.90          # title similarity required to accept a Crossref match

def norm_title(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

def similar(a, b):
    """Token-overlap ratio — robust to Scholar's truncation and punctuation."""
    ta, tb = set(norm_title(a).split()), set(norm_title(b).split())
    if not ta or not tb: return 0.0
    return len(ta & tb) / max(len(ta), len(tb))

_OWN_TITLES = None
def own_titles():
    """Title -> DOI for every Arcadia/Radial work we track.

    Checked BEFORE Crossref, because a large share of Scholar's citing works
    for these publications are other Stacks publications. Crossref does not
    hold them (they are DataCite DOIs), so a Crossref-first lookup would miss
    them entirely or match something unrelated.
    """
    global _OWN_TITLES
    if _OWN_TITLES is not None:
        return _OWN_TITLES
    _OWN_TITLES = {}
    base = os.path.expanduser("~/Claude/projects/astera/openalex")
    for f in ("datacite_records.json", "datacite_records_radial.json"):
        p = os.path.join(base, f)
        if not os.path.exists(p):
            continue
        for r in json.load(open(p)):
            a = r["data"]["attributes"]
            t = norm_title((a.get("titles") or [{}])[0].get("title"))
            if t:
                _OWN_TITLES.setdefault(t, norm_doi(r["data"]["id"]))
    return _OWN_TITLES

def match_own(title):
    """Exact normalised-title match against our corpus, then fuzzy."""
    t = norm_title(title)
    if not t:
        return None, 0.0
    own = own_titles()
    if t in own:
        return own[t], 1.0
    best, score = None, 0.0
    for ot, d in own.items():
        s = similar(title, ot)
        if s > score:
            best, score = d, s
    return (best, score) if score >= MIN_SIM else (None, score)

def match_datacite(title):
    """Search DataCite for an Arcadia/Radial work by title.

    The own-corpus index is built from a local snapshot, so anything published
    since goes unmatched — 'Evaluation of Alcalase pretreatment for
    Chlamydomonas reinhardtii CRISPR knock-in' is a real Stacks pub
    (10.57844/arcadia-pdu7-q2zz, 2026) that the snapshot predates. Querying the
    registry directly keeps new publications from silently losing their edges.
    """
    q = urllib.parse.urlencode({"query": f'titles.title:"{title[:120]}"',
                                "page[size]": 5})
    try:
        req = urllib.request.Request("https://api.datacite.org/dois?" + q,
                                     headers={"User-Agent": UA,
                                              "Accept": "application/vnd.api+json"})
        d = json.loads(urllib.request.urlopen(req, timeout=40).read().decode())
    except Exception:
        return None, 0.0
    best, score = None, 0.0
    for r in d.get("data", []):
        doi = norm_doi(r["id"])
        if not is_own(doi):
            continue
        t = ((r["attributes"].get("titles") or [{}])[0].get("title") or "")
        s = similar(title, t)
        if s > score:
            best, score = doi, s
    return (best, score) if score >= MIN_SIM else (None, score)


def _is_component(doi):
    """Crossref registers supplementary components (figures, SI files) as DOIs
    suffixed onto the parent: 10.1021/acs.analchem.6c00260.s003. They share the
    parent's title exactly, so a title match can land on one. Never an edge."""
    return bool(re.search(r"\.s\d{3,}$", doi or ""))

def crossref_by_title(title, year=None):
    """Resolve a Scholar title to a DOI.

    Two refinements learned from validating against known-good citing works:

    1. A preprint and its published version share a title, so similarity alone
       picks whichever Crossref ranks first — in one test the bioRxiv preprint
       beat the journal article. `year` breaks that tie toward the version
       Scholar actually listed.
    2. Supplementary components (`...s003`) carry the parent's exact title and
       must be rejected outright.
    """
    q = urllib.parse.urlencode({"query.bibliographic": title, "rows": 5,
                                "select": "DOI,title,issued,type",
                                "mailto": "alex.wade@astera.org"})
    try:
        req = urllib.request.Request("https://api.crossref.org/works?" + q, headers={"User-Agent": UA})
        d = json.loads(urllib.request.urlopen(req, timeout=40).read().decode())
    except Exception:
        return None, 0.0

    try:
        want_year = int(str(year)[:4]) if year else None
    except ValueError:
        want_year = None

    best, score = None, 0.0
    for it in (d.get("message") or {}).get("items") or []:
        doi = norm_doi(it.get("DOI"))
        if _is_component(doi):
            continue
        t = (it.get("title") or [""])[0]
        s = similar(title, t)
        if s < MIN_SIM:
            continue
        # Prefer the year Scholar reported, and a version of record over a
        # preprint when both match the title equally well.
        parts = ((it.get("issued") or {}).get("date-parts") or [[None]])[0]
        yr = parts[0] if parts else None
        if want_year and yr == want_year:
            s += 0.05
        if it.get("type") == "posted-content":
            s -= 0.03
        if s > score:
            best, score = it, s
    if best:
        return norm_doi(best.get("DOI")), min(score, 1.0)
    return None, score

def cited_from_filename(fname):
    """Derive the cited DOI from the export's filename.

    Accepts either form, because both are natural to type:
        10.57844_arcadia-33b4-4dc5.csv   full DOI, "/" written as "_"
        arcadia-33b4-4dc5.csv            just the suffix

    A bare suffix is matched against the DOIs we actually track rather than
    guessed at, so an unrecognised stem fails loudly instead of inventing a
    prefix.
    """
    stem = re.sub(r"\.csv$", "", fname, flags=re.I)
    full = norm_doi(stem.replace("_", "/"))
    if is_own(full):
        return full
    suffix = stem.lower()
    hits = [d for d in own_titles().values() if d.split("/", 1)[-1] == suffix]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        print(f"  {fname}: suffix {suffix!r} matches {len(hits)} DOIs — rename with the full DOI")
    return None

def import_file(path, con, dry=False):
    fname = os.path.basename(path)
    cited = cited_from_filename(fname)
    if not cited:
        print(f"  {fname}: cannot derive a cited DOI from the filename — skipped")
        return 0, 0
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))

    # PoP has two CSV exports and they are easy to confuse. `Save As CSV`
    # writes one row per result; `Save Metrics as CSV` writes a single summary
    # row (Papers / Citations / h_index / …) with no results in it at all.
    # Detect the metrics shape and say so, rather than reporting "0 resolved"
    # and leaving the cause to be guessed at.
    if rows and "Title" not in (rows[0] or {}) and "Papers" in (rows[0] or {}):
        r = rows[0]
        print(f"  {fname}: this is a METRICS export, not a results export.")
        print(f"      It reports {r.get('Papers','?')} papers / {r.get('Citations','?')} citations "
              f"as a summary, but contains no citing works.")
        print(f"      In the citing-works tab use File > Save As CSV  (not Save Metrics as CSV),")
        print(f"      with Edit > Check All first.")
        return 0, 0

    pairs, unmatched, internal = [], [], 0
    for r in rows:
        title = (r.get("Title") or "").strip()
        doi = norm_doi(r.get("DOI") or "")
        how = "doi-in-export"

        if not doi and title:
            # Tier 1: our own corpus (Stacks pubs citing Stacks pubs)
            doi, score = match_own(title)
            how = "own-corpus"
            if not doi:
                # Tier 2: the live DataCite registry (catches Stacks pubs newer
                # than the local snapshot)
                doi, score = match_datacite(title)
                how = "datacite-title"
                time.sleep(0.15)
            if not doi:
                # Tier 3: Crossref by title
                doi, score = crossref_by_title(title, r.get("Year"))
                how = "crossref-title"
                time.sleep(0.15)
            if not doi:
                unmatched.append({"Title": title, "Year": r.get("Year", ""),
                                  "Authors": r.get("Authors", ""),
                                  "best_similarity": round(score, 2)})
                continue
        if not doi:
            continue

        if doi == cited:
            continue                         # a work cannot cite itself
        # Intra-corpus citations are real and are KEPT, not filtered. They are
        # identifiable later from the prefix, which is better than silently
        # dropping them — but they are counted here so the split is visible.
        if is_own(doi):
            internal += 1
        pairs.append((cited, doi, how))
    if unmatched:
        with open(path + ".unmatched.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["Title", "Year", "Authors", "best_similarity"])
            w.writeheader(); w.writerows(unmatched)
    print(f"  {fname:<34} rows={len(rows):>3}  resolved={len(pairs):>3} "
          f"(internal={internal})  unmatched={len(unmatched):>3}")
    if dry:
        # Count what WOULD be new rather than returning a placeholder zero.
        # Returning 0 here made a dry run print "12 edges resolved, 0 new",
        # which reads as "checked, found nothing" when nothing was checked --
        # the same ambiguous-zero the harvest report works hard to avoid.
        would_be_new = sum(
            1 for c, g, _ in pairs
            if not con.execute("SELECT 1 FROM edge WHERE cited_doi=? AND citing_doi=?",
                               (c, g)).fetchone())
        return would_be_new, len(pairs)
    new, seen = record_edges(con, pairs, "google-scholar")
    return new, seen

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    files = args or sorted(glob.glob(os.path.join(DIR, "*.csv")))
    files = [f for f in files if not f.endswith(".unmatched.csv")]
    if not files:
        print(f"No CSVs in {DIR}/.  Export one per cited work from PoP:")
        print('  select a row -> right-click -> "Retrieve Citing Works in Publish or Perish"')
        print("  -> save as CSV -> scholar-citing/10.57844_arcadia-xxxx-xxxx.csv")
        print("\nSee scholar_worklist.csv for the prioritised list.")
        return
    con = connect()
    started = datetime.now().isoformat(timespec="seconds")
    tot_new = tot_seen = 0
    for f in files:
        n, s = import_file(f, con, dry)
        tot_new += n; tot_seen += s
    if not dry:
        log_run(con, "google-scholar", started, datetime.now().isoformat(timespec="seconds"),
                tot_new, tot_seen, note=f"{len(files)} per-work exports")
    print(f"\n{len(files)} file(s): {tot_seen} edges resolved, {tot_new} new"
          + ("   [dry run — nothing written]" if dry else ""))

if __name__ == "__main__":
    main()
