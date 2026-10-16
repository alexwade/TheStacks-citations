#!/usr/bin/env python3
"""Tier 1 — harvest inbound citation edges into the local store.

Each source is an adapter returning (cited_doi, citing_doi, source_ref) triples.
The store deduplicates; adapters do not need to care whether an edge is already
known, which keeps them simple and makes re-runs idempotent.

Usage:
    python3 harvest.py                    # every live source
    python3 harvest.py opencitations
    python3 harvest.py tsv citation_edges.tsv
    python3 harvest.py --no-slack ...     # skip the Slack summary

Every invocation posts one summary to Slack when SLACK_WEBHOOK_URL is set (see
notify.py) -- one message per run, not one per source, so a full harvest does
not fan out into five notifications. With no webhook configured the summary is
printed and the harvest is otherwise unaffected.
"""
import csv, json, sys, time, urllib.request, urllib.error, urllib.parse
from datetime import datetime
import re
from citations import connect, record_edges, log_run, own_dois, norm_doi, is_own

def looks_like_doi(s):
    """DataCite Events records relations to arbitrary URLs — GitHub trees,
    landing pages, accession numbers. Only DOI-shaped identifiers belong in the
    citing column; anything else cannot be enriched or linked as a publication."""
    return bool(re.match(r"^10\.\d{4,9}/\S+$", norm_doi(s)))

UA = "astera-data-citations/1.0 (mailto:alex.wade@astera.org)"
MAILTO = "alex.wade@astera.org"        # OpenAlex polite pool

def _get(url, timeout=45, retries=3):
    for a in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                       "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(2 ** (a + 2)); continue
            if e.code == 404:
                return None
            if a == retries - 1:
                return None
        except Exception:
            if a == retries - 1:
                return None
            time.sleep(2 ** a)
    return None

# ---------------------------------------------------------------- adapters

def src_opencitations(con):
    """OpenCitations Index v2. Citing works arrive as an id bundle; prefer the
    DOI, fall back to arXiv/PMID/OMID so works without a DOI are not dropped."""
    out = []
    for cited in own_dois(con):
        rows = _get(f"https://api.opencitations.net/index/v2/citations/doi:{cited}")
        for e in rows or []:
            ids = (e.get("citing") or "").split()
            pick = (next((i for i in ids if i.startswith("doi:")), None)
                    or next((i for i in ids if i.startswith(("arxiv:", "pmid:"))), None)
                    or next((i for i in ids if i.startswith("omid:")), None))
            if pick:
                out.append((cited, pick.split(":", 1)[1], e.get("oci")))
        time.sleep(0.35)                        # 180 req/min cap
    return out

def src_datacite_events(con):
    """DataCite Events. Direction depends on which end our DOI sits at, so both
    subj and obj are inspected rather than assuming one layout."""
    IN_REL  = {"is-referenced-by", "is-cited-by"}
    OUT_REL = {"references", "cites"}
    out = []
    for cited in own_dois(con):
        d = _get("https://api.datacite.org/events?doi=" + cited + "&page[size]=1000")
        for ev in ((d or {}).get("data") or []):
            a = ev["attributes"]
            subj, obj, rel = a["subj-id"].lower(), a["obj-id"].lower(), a["relation-type-id"]
            ours_subj = cited in subj
            other = a["obj-id"] if ours_subj else a["subj-id"]
            inbound = (ours_subj and rel in IN_REL) or (not ours_subj and rel in OUT_REL)
            if inbound and not is_own(other) and looks_like_doi(other):
                out.append((cited, other, ev.get("id")))
        time.sleep(0.25)
    return out

def src_openalex(con):
    """OpenAlex `cites:` filter — the highest-yield source tested (+33% on a
    store already holding Corpus, OpenCitations and DataCite Events edges).

    Two calls per DOI: resolve the work id, then page citing works by cursor.
    `select=doi` keeps the payload small; works without a DOI are skipped rather
    than stored under an OpenAlex id that nothing else can join on."""
    out = []
    for cited in own_dois(con):
        w = _get("https://api.openalex.org/works/doi:" + urllib.parse.quote(cited, safe="")
                 + "?select=id,cited_by_count&mailto=" + MAILTO)
        if not w or not w.get("cited_by_count"):
            time.sleep(0.12); continue
        wid = w["id"].rsplit("/", 1)[-1]
        cursor = "*"
        while cursor:
            d = _get("https://api.openalex.org/works?filter=cites:" + wid +
                     "&select=doi&per-page=200&cursor=" + cursor + "&mailto=" + MAILTO)
            if not d or not d.get("results"):
                break
            for r in d["results"]:
                if r.get("doi"):
                    out.append((cited, r["doi"], wid))
            cursor = (d.get("meta") or {}).get("next_cursor")
            time.sleep(0.12)
        time.sleep(0.12)
    return out

def src_europepmc(con):
    """Europe PMC full-text search for the DOI as a literal string.

    Mechanically different from every other source here: it matches the DOI
    wherever it appears in the full text — Data Availability Statements, methods,
    accession lists — not only in a parsed reference list. FINDINGS.md showed
    that is exactly where data citations live, which is why a source yielding
    only ~20 edges still earns a place.

    A hit means the citing paper mentions the DOI; for a dataset DOI that is the
    citation. Self-mentions are filtered by `is_own`."""
    out = []
    for cited in own_dois(con):
        d = _get("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%22"
                 + urllib.parse.quote(cited, safe="")
                 + "%22&format=json&pageSize=100&resultType=core")
        for r in ((d or {}).get("resultList") or {}).get("result") or []:
            doi = r.get("doi")
            if doi and not is_own(doi):
                out.append((cited, doi, r.get("id")))
        time.sleep(0.25)
    return out

def src_tsv(con, path):
    """Import a two-column extract (dataset_id, publication_doi) — e.g. a hand
    export from the Make Data Count Data Citation Corpus."""
    out = []
    with open(path, newline="") as f:
        delim = "\t" if path.endswith((".tsv", ".txt")) else ","
        for row in csv.DictReader(f, delimiter=delim):
            cited = row.get("dataset_id") or row.get("cited_doi") or row.get("cited")
            citing = row.get("publication_doi") or row.get("citing_doi") or row.get("citing")
            if cited and citing:
                out.append((cited, citing, row.get("id")))
    return out

def src_data_citation_corpus(con):
    """Make Data Count Data Citation Corpus, queried live from BigQuery (CC0).

    Implemented in sources_bigquery.py. Requires the bq CLI, an authenticated
    account, and the published table path in bq_table.txt (discoverable with
    `python3 sources_bigquery.py --discover`).

    Falls back with a clear message rather than a traceback when either is
    missing, so `harvest.py` with no arguments still runs the other sources.
    """
    try:
        from sources_bigquery import fetch
    except ImportError as e:
        raise NotImplementedError(f"sources_bigquery.py not importable: {e}")
    try:
        return fetch()
    except RuntimeError as e:
        raise NotImplementedError(str(e))

SOURCES = {
    "openalex":             src_openalex,
    "europepmc":            src_europepmc,
    "opencitations":        src_opencitations,
    "datacite-events":      src_datacite_events,
    "tsv":                  src_tsv,
    "data-citation-corpus": src_data_citation_corpus,
}

def run(name, *args, con=None):
    """Harvest one source. `con` is passed in when several sources run in the
    same invocation, so they share a connection and one closing summary."""
    own_con = con is None
    if own_con:
        con = connect()
    started = datetime.now().isoformat(timespec="seconds")
    label = "data-citation-corpus" if name == "tsv" else name   # tsv imports are DCC extracts
    try:
        pairs = SOURCES[name](con, *args)
    except NotImplementedError as e:
        print(f"  {name}: {e}")
        if own_con:
            con.close()
        return None
    new, seen = record_edges(con, pairs, label)
    log_run(con, label, started, datetime.now().isoformat(timespec="seconds"), new, seen,
            note=" ".join(args))
    print(f"  {label:<22} {seen:>4} edges reported, {new:>3} new")
    if own_con:
        con.close()
    return label

if __name__ == "__main__":
    argv = [a for a in sys.argv[1:] if a != "--no-slack"]
    slack = "--no-slack" not in sys.argv

    con = connect()
    ran = []
    if argv:
        ran.append(run(argv[0], *argv[1:], con=con))
    else:
        print("harvesting live sources:")
        for s in ("openalex", "europepmc", "opencitations", "datacite-events",
                  "data-citation-corpus"):
            ran.append(run(s, con=con))
    ran = [r for r in ran if r]

    if ran:
        from notify import notify_harvest
        notify_harvest(con, ran=ran, send=slack)
    con.close()
