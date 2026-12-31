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
    python3 harvest.py --full ...         # ignore incremental state; full query for every DOI

Every invocation posts one summary to Slack when SLACK_WEBHOOK_URL is set (see
notify.py) -- one message per run, not one per source, so a full harvest does
not fan out into five notifications. With no webhook configured the summary is
printed and the harvest is otherwise unaffected.
"""
import csv, json, os, sys, time, urllib.request, urllib.error, urllib.parse
from datetime import date, datetime, timedelta
import re
from citations import connect, record_edges, log_run, own_dois, norm_doi, is_own

def looks_like_doi(s):
    """DataCite Events records relations to arbitrary URLs — GitHub trees,
    landing pages, accession numbers. Only DOI-shaped identifiers belong in the
    citing column; anything else cannot be enriched or linked as a publication."""
    return bool(re.match(r"^10\.\d{4,9}/\S+$", norm_doi(s)))

UA = "astera-data-citations/1.0 (mailto:alex.wade@astera.org)"
MAILTO = "alex.wade@astera.org"        # OpenAlex polite pool

# ---------------------------------------------------------------- incremental state
#
# A DOI gets a FULL query if it is new to a source, if its last full query is
# older than FULL_EVERY_DAYS, or if the run is started with --full. Otherwise it
# gets the cheap incremental query. See harvest_state in schema.sql.
FULL_EVERY_DAYS = 30
OVERLAP_DAYS = 2                       # re-ask a little before the last check, for index lag
FORCE_FULL = "--full" in sys.argv

def state(con, source, doi):
    r = con.execute("SELECT * FROM harvest_state WHERE source=? AND doi=?",
                    (source, doi)).fetchone()
    return dict(r) if r else {}

def save_state(con, source, doi, **kw):
    cur = state(con, source, doi)
    cur.update({k: v for k, v in kw.items()})
    con.execute("INSERT INTO harvest_state (source, doi, last_checked, last_full, ext_id, ext_count) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(source, doi) DO UPDATE SET "
                "last_checked=excluded.last_checked, last_full=excluded.last_full, "
                "ext_id=excluded.ext_id, ext_count=excluded.ext_count",
                (source, doi, cur.get("last_checked"), cur.get("last_full"),
                 cur.get("ext_id"), cur.get("ext_count")))

def needs_full(st):
    if FORCE_FULL or not st.get("last_full") or not st.get("last_checked"):
        return True
    return date.fromisoformat(st["last_full"]) < date.today() - timedelta(days=FULL_EVERY_DAYS)

def openalex_auth():
    """Optional OpenAlex API key. Without one, requests share a small free daily
    budget with everyone on the same IP address."""
    try:
        from config import env
        k = env("OPENALEX_API_KEY")
    except Exception:
        k = os.environ.get("OPENALEX_API_KEY", "")
    return ("&api_key=" + urllib.parse.quote(k)) if k else ("&mailto=" + MAILTO)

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

    Incremental. Each DOI is looked up singly for its work id and cited_by_count
    (OpenAlex's list endpoint does not find Stacks works by id or DOI, so this
    step cannot be batched). The `cites:` query then runs only for works whose
    count changed since their last full query, or that are due a full query, and
    those queries ARE batched: `cites:W1|W2|…`, with each citing work attributed
    to the cited works it lists in `referenced_works`.

    `select=doi` keeps the payload small; works without a DOI are skipped rather
    than stored under an OpenAlex id that nothing else can join on."""
    SRC, BATCH = "openalex", 25
    auth = openalex_auth()
    out, due, skipped = [], {}, 0
    today = date.today().isoformat()
    for cited in own_dois(con):
        w = _get("https://api.openalex.org/works/doi:" + urllib.parse.quote(cited, safe="")
                 + "?select=id,cited_by_count" + auth)
        time.sleep(0.12)
        if not w:
            continue
        wid, n = w["id"].rsplit("/", 1)[-1], int(w.get("cited_by_count") or 0)
        st = state(con, SRC, cited)
        if n and (needs_full(st) or st.get("ext_count") != n or st.get("ext_id") != wid):
            due[wid] = (cited, n)
        else:
            skipped += 1
            save_state(con, SRC, cited, last_checked=today, ext_id=wid,
                       last_full=st.get("last_full") or (today if not n else None),
                       ext_count=st.get("ext_count") if n else 0)
    failed, requests = [], [0]

    def fetch(group):
        """All citing works for a group of cited ids, or None if any page failed."""
        found, cursor = [], "*"
        while cursor:
            d = _get("https://api.openalex.org/works?filter=cites:" + "|".join(sorted(group)) +
                     "&select=doi,referenced_works&per-page=200&cursor=" + cursor + auth)
            requests[0] += 1
            if d is None:
                return None
            for r in d.get("results") or []:
                if not r.get("doi"):
                    continue
                for ref in r.get("referenced_works") or []:
                    rid = ref.rsplit("/", 1)[-1]
                    if rid in group:
                        found.append((due[rid][0], r["doi"], rid))
            cursor = (d.get("meta") or {}).get("next_cursor") if d.get("results") else None
            time.sleep(0.12)
        return found

    def harvest_group(group):
        found = fetch(group)
        if found is None and len(group) > 1:
            # One slow or failed page should not hold back the whole batch:
            # split it and retry the halves, down to single works.
            g = sorted(group)
            harvest_group(set(g[:len(g) // 2])); harvest_group(set(g[len(g) // 2:]))
            return
        if found is None:
            failed.append(next(iter(group)))
            return
        out.extend(found)
        for rid in group:            # only a complete answer moves the state on
            cited, n = due[rid]
            save_state(con, SRC, cited, last_checked=today, last_full=today,
                       ext_id=rid, ext_count=n)

    wids = sorted(due)
    for i in range(0, len(wids), BATCH):
        harvest_group(set(wids[i:i + BATCH]))
    con.commit()
    print(f"  openalex: cites queried for {len(due)} work(s) in {requests[0]} request(s); "
          f"{skipped} unchanged, skipped" + (f"; {len(failed)} FAILED, retried next run" if failed else ""))
    return out

def src_europepmc(con):
    """Europe PMC full-text search for the DOI as a literal string.

    Mechanically different from every other source here: it matches the DOI
    wherever it appears in the full text — Data Availability Statements, methods,
    accession lists — not only in a parsed reference list. FINDINGS.md showed
    that is exactly where data citations live, which is why a source yielding
    only ~20 edges still earns a place.

    A hit means the citing paper mentions the DOI; for a dataset DOI that is the
    citation. Self-mentions are filtered by `is_own`.

    Incremental: a DOI that had a full query in the last FULL_EVERY_DAYS is asked
    only for papers Europe PMC first indexed since its last check (FIRST_IDATE,
    an index date, so old papers indexed late are still caught). Incremental DOIs
    are asked about GROUP at a time with OR, since most nights nothing is new;
    only a group with hits is then asked about one DOI at a time, to attribute
    each hit to the DOI it mentions."""
    SRC, GROUP = "europepmc", 20
    out, requests = [], [0]
    today = date.today()
    URL = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={}"
           "&format=json&pageSize=100&resultType={}")

    def search(q, result_type="core"):
        requests[0] += 1
        d = _get(URL.format(urllib.parse.quote(q, safe=""), result_type))
        time.sleep(0.25)
        return d

    def collect(cited, d):
        for r in (d.get("resultList") or {}).get("result") or []:
            doi = r.get("doi")
            if doi and not is_own(doi):
                out.append((cited, doi, r.get("id")))

    def since_of(st):
        return date.fromisoformat(st["last_checked"]) - timedelta(days=OVERLAP_DAYS)

    full, inc = [], []
    for cited in own_dois(con):
        st = state(con, SRC, cited)
        (full if needs_full(st) else inc).append((cited, st))

    for cited, st in full:
        d = search('"' + cited + '"')
        if d is not None:
            collect(cited, d)
            save_state(con, SRC, cited, last_checked=today.isoformat(), last_full=today.isoformat())

    for i in range(0, len(inc), GROUP):
        group = inc[i:i + GROUP]
        since = min(since_of(st) for _, st in group).isoformat()
        idate = f" AND FIRST_IDATE:[{since} TO *]"
        d = search("(" + " OR ".join('"' + c + '"' for c, _ in group) + ")" + idate, "lite")
        if d is None:
            continue                 # state unchanged: asked again next run
        if int(d.get("hitCount") or 0):
            for cited, st in group:  # something new in this group: attribute it
                e = search('"' + cited + '"' + idate)
                if e is None:
                    continue
                collect(cited, e)
                save_state(con, SRC, cited, last_checked=today.isoformat(),
                           last_full=st.get("last_full"))
        else:
            for cited, st in group:
                save_state(con, SRC, cited, last_checked=today.isoformat(),
                           last_full=st.get("last_full"))
    con.commit()
    print(f"  europepmc: {len(full)} full, {len(inc)} incremental, {requests[0]} request(s)")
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

def src_scholar_serpapi(con):
    """Google Scholar via SerpApi: counts every run, citing works only where a
    count went up. Needs SERPAPI_KEY; SERPAPI_MAX_SEARCHES caps a run (60)."""
    import serpapi_scholar
    try:
        return serpapi_scholar.poll(con)
    except (RuntimeError, serpapi_scholar.Budget) as e:
        raise NotImplementedError(str(e))

SOURCES = {
    "openalex":             src_openalex,
    "google-scholar-serpapi": src_scholar_serpapi,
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
    argv = [a for a in sys.argv[1:] if a not in ("--no-slack", "--full")]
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
