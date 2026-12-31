#!/usr/bin/env python3
"""Google Scholar via SerpApi: an experiment to replace the Publish or Perish step.

See SERPAPI.md for the plan. This is phase 1 (the trial): it fetches Scholar's
citation counts and citing works through SerpApi, resolves the citing works to
DOIs with the SAME resolvers the PoP importer uses, and compares the result with
what PoP found. It writes nothing to citations.db unless --write is given.

Commands
--------
    python3 serpapi_scholar.py account
        Plan, searches used and searches left. Free: does not use a search.

    python3 serpapi_scholar.py counts
        Page through  source:"The Stacks"  and record each work's Scholar count
        and cites_id in serpapi-cache/works.json.  About 1 search per 20 works.

    python3 serpapi_scholar.py citing <doi-or-suffix> [...]
        Fetch the works citing each given work (1 search per 20 citing works,
        plus 1 to find the work if `counts` did not), and resolve them to DOIs.

    python3 serpapi_scholar.py compare <doi-or-suffix> [...]
        Same as `citing`, then compare with the PoP export in scholar-citing/
        (by title) and with the google-scholar edges in citations.db (by DOI).

Options
-------
    --max-searches N   Stop before using more than N searches this run (default 25).
    --write            Record counts / edges in citations.db under the source
                       google-scholar-serpapi (PoP's stay under google-scholar).
                       Off by default.
    --refresh          Ignore the cache and fetch again.

Each SerpApi response is cached in serpapi-cache/ keyed by its query, so
re-running a command costs no searches. The cache holds no API key.
"""
import csv, glob, hashlib, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import date, datetime

from citations import connect, norm_doi, is_own, own_dois, record_edges, log_run
from config import require
from import_scholar import slug
from import_scholar_edges import (norm_title, similar, own_titles, match_own,
                                  match_datacite, crossref_by_title, MIN_SIM, UA)

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "serpapi-cache")
WORKS = os.path.join(CACHE, "works.json")
POP_DIR = os.path.join(HERE, "scholar-citing")
ENDPOINT = "https://serpapi.com/search.json"
SOURCE = "google-scholar-serpapi"   # its own id, so PoP and SerpApi claims sit side by side
POP_SOURCE = "google-scholar"
PAGE = 20                      # Scholar's maximum results per request


class Budget(Exception):
    pass


class Client:
    """SerpApi calls with a cache and a per-run search cap."""

    def __init__(self, max_searches=25, refresh=False):
        self.max = max_searches
        self.refresh = refresh
        self.used = 0          # searches charged this run
        self.cached = 0        # responses served from the cache
        self._key = None
        os.makedirs(CACHE, exist_ok=True)

    @property
    def key(self):
        if self._key is None:
            self._key = require("SERPAPI_KEY", "sign up at serpapi.com, then copy the key "
                                "from serpapi.com/manage-api-key")
        return self._key

    def search(self, **params):
        params = {"engine": "google_scholar", "hl": "en", **params}
        tag = json.dumps(params, sort_keys=True)
        path = os.path.join(CACHE, hashlib.sha1(tag.encode()).hexdigest()[:16] + ".json")
        if not self.refresh and os.path.exists(path):
            self.cached += 1
            return json.load(open(path))["response"]
        if self.used >= self.max:
            raise Budget(f"search cap of {self.max} reached (raise it with --max-searches)")
        url = ENDPOINT + "?" + urllib.parse.urlencode({**params, "api_key": self.key})
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}),
                                         timeout=90).read().decode()
            data = json.loads(raw)
        except urllib.error.HTTPError as e:
            # SerpApi puts the reason in a JSON body; never echo the URL (it holds the key)
            try:
                msg = json.loads(e.read().decode()).get("error", "")
            except Exception:
                msg = ""
            raise RuntimeError(f"SerpApi HTTP {e.code}: {msg or e.reason}") from None
        self.used += 1
        err = data.get("error", "")
        # An empty result set comes back as an "error"; it is an answer, not a failure.
        if err and "hasn't returned any results" not in err:
            raise RuntimeError(f"SerpApi: {err}")
        json.dump({"params": params, "fetched": datetime.now().isoformat(timespec="seconds"),
                   "response": data}, open(path, "w"), indent=1)
        return data

    def pages(self, until=None, **params):
        """Yield organic results across pages until Scholar runs out, or until
        `until(page_results)` says the rest is not worth a search."""
        start = 0
        while True:
            d = self.search(**params, num=PAGE, start=start)
            res = d.get("organic_results") or []
            yield from res
            if len(res) < PAGE or not (d.get("serpapi_pagination") or {}).get("next"):
                return
            if until and until(res):
                return
            start += PAGE


# ---------------------------------------------------------------- result fields

def year_of(r):
    m = re.findall(r"\b(19\d{2}|20\d{2})\b", (r.get("publication_info") or {}).get("summary", ""))
    return m[-1] if m else ""

def cited_by(r):
    cb = (r.get("inline_links") or {}).get("cited_by") or {}
    return cb.get("cites_id"), int(cb.get("total") or 0)

def doi_in(r):
    """A DOI Scholar exposes in the result link, if any (rare)."""
    m = re.search(r"(10\.\d{4,9}/[^\s?#]+)", urllib.parse.unquote(r.get("link") or ""))
    if not m:
        return ""
    # Publisher landing pages put a view name after the DOI in the path
    # (Frontiers: .../10.3389/fbinf.2026.1891949/full). Strip the known ones.
    d = re.sub(r"/(full|abstract|pdf|epdf|fulltext|full-text|html|meta|summary)$", "",
               m.group(1), flags=re.I)
    return norm_doi(d)


# ---------------------------------------------------------------- our works

def our_works():
    """DOI -> title, and slug -> DOI, for every Arcadia/Radial work we track."""
    titles = {d: t for t, d in own_titles().items()}
    by_slug = {}
    base = os.path.expanduser("~/Claude/projects/astera/openalex")
    for f in ("datacite_records.json", "datacite_records_radial.json"):
        p = os.path.join(base, f)
        if os.path.exists(p):
            for r in json.load(open(p)):
                s = slug(r["data"]["attributes"].get("url"))
                if s:
                    by_slug.setdefault(s, norm_doi(r["data"]["id"]))
    return titles, by_slug

def datacite_title(doi):
    try:
        req = urllib.request.Request(f"https://api.datacite.org/dois/{doi}",
                                     headers={"User-Agent": UA})
        a = json.loads(urllib.request.urlopen(req, timeout=40).read().decode())["data"]["attributes"]
        return (a.get("titles") or [{}])[0].get("title") or ""
    except Exception:
        return ""

def resolve_cited(arg, con):
    """Accept a full DOI or a bare suffix such as arcadia-1896-ke33."""
    d = norm_doi(arg)
    if is_own(d):
        return d
    hits = [x for x in own_dois(con) if x.split("/", 1)[-1] == arg.lower()]
    if len(hits) == 1:
        return hits[0]
    raise SystemExit(f"{arg}: not a DOI we track" + (f" ({len(hits)} matches)" if hits else ""))

def load_works():
    return json.load(open(WORKS)) if os.path.exists(WORKS) else {}

def save_works(w):
    json.dump(w, open(WORKS, "w"), indent=1, sort_keys=True)


# ---------------------------------------------------------------- counts

def ours(r):
    """Does this Scholar result live on a Stacks site?"""
    return bool(slug(r.get("link")))

def cmd_counts(cl, con, write):
    titles, by_slug = our_works()
    title_idx = {norm_title(t): d for d, t in titles.items()}
    works, unmatched, foreign = load_works(), [], 0
    # source:"The Stacks" also matches anything with "stacks" in its venue (library
    # journals, books). Once a whole page has no Stacks links, stop paying for more.
    for r in cl.pages(q='source:"The Stacks"', until=lambda res: not any(ours(x) for x in res)):
        if not ours(r):
            foreign += 1
            continue
        s = slug(r.get("link"))
        doi, how = (by_slug.get(s), "url-slug") if s in by_slug else (None, None)
        if not doi:
            doi, how = title_idx.get(norm_title(r.get("title"))), "title"
        if not doi:
            # The local snapshot predates the newest publications; ask DataCite.
            # Costs no SerpApi search.
            doi, _ = match_datacite(r.get("title", "")); how = "datacite-title"
            time.sleep(0.15)
        if not doi:
            unmatched.append(r.get("title", ""))
            continue
        cid, n = cited_by(r)
        works[doi] = {"cites_id": cid, "count": n, "title": r.get("title", ""),
                      "matched_by": how, "as_of": date.today().isoformat()}
    save_works(works)
    counted = [w for w in works.values() if w["as_of"] == date.today().isoformat()]
    print(f"matched {len(counted)} works, {sum(w['count'] for w in counted)} citations; "
          f"{sum(1 for w in counted if w['count'])} with at least one")
    print(f"skipped {foreign} results not on a Stacks site")
    if unmatched:
        print(f"unmatched {len(unmatched)} Stacks results (no DOI found by slug, title or DataCite):")
        for t in unmatched:
            print(f"    {t[:80]}")
    if write:
        today = date.today().isoformat()
        for doi, w in works.items():
            if w["as_of"] != today:
                continue
            con.execute(
                "INSERT INTO source_count (cited_doi, source, count, as_of, method, matched_by, recorded) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(cited_doi, source) DO UPDATE SET "
                "count=excluded.count, as_of=excluded.as_of, method=excluded.method, "
                "matched_by=excluded.matched_by, recorded=excluded.recorded",
                (doi, SOURCE, w["count"], today, "serpapi", w["matched_by"], today))
        con.commit()
        print(f"counts written to source_count (source {SOURCE})")


# ---------------------------------------------------------------- citing works

def find_work(cl, doi, works):
    """Look a work up by title to get its cites_id, if `counts` did not."""
    if doi in works and works[doi].get("cites_id") is not None:
        return works[doi]
    titles, _ = our_works()
    title = titles.get(doi) or datacite_title(doi)
    if not title:
        raise RuntimeError(f"{doi}: no title to search Scholar for")
    d = cl.search(q=f'"{title}"')
    best, score = None, 0.0
    for r in d.get("organic_results") or []:
        s = similar(title, r.get("title", ""))
        if s > score:
            best, score = r, s
    if not best or score < MIN_SIM:
        works[doi] = {"cites_id": None, "count": 0, "title": title, "matched_by": "not-found",
                      "as_of": date.today().isoformat()}
    else:
        cid, n = cited_by(best)
        works[doi] = {"cites_id": cid, "count": n, "title": best.get("title", ""),
                      "matched_by": "title-search", "as_of": date.today().isoformat()}
    save_works(works)
    return works[doi]

def resolve(r):
    """The PoP importer's three tiers, plus a DOI Scholar happens to expose."""
    title, doi = (r.get("title") or "").strip(), doi_in(r)
    if doi:
        return doi, "doi-in-link", 1.0
    doi, s = match_own(title)
    if doi:
        return doi, "own-corpus", s
    doi, s = match_datacite(title); time.sleep(0.15)
    if doi:
        return doi, "datacite-title", s
    doi, s = crossref_by_title(title, year_of(r)); time.sleep(0.15)
    if doi:
        return doi, "crossref-title", s
    return None, "unmatched", s

def citing(cl, doi, works):
    w = find_work(cl, doi, works)
    if not w.get("cites_id"):
        print(f"  {doi}: not found on Scholar")
        return w, []
    if w["count"] == 0:
        return w, []
    rows = []
    for r in cl.pages(cites=w["cites_id"]):
        g, how, s = resolve(r)
        rows.append({"title": r.get("title", ""), "year": year_of(r),
                     "authors": (r.get("publication_info") or {}).get("summary", "")[:80],
                     "doi": g or "", "how": how, "similarity": round(s, 2)})
    return w, rows

def report(doi, w, rows):
    res = [r for r in rows if r["doi"] and r["doi"] != doi]
    print(f"\n{doi}  Scholar count {w['count']}, citing works fetched {len(rows)}, "
          f"resolved {len(res)} (internal {sum(1 for r in res if is_own(r['doi']))}), "
          f"unmatched {sum(1 for r in rows if not r['doi'])}")
    for r in rows:
        print(f"    {r['how']:<15} {r['doi'] or '-':<42} {r['year']:<5} {r['title'][:60]}")

def cmd_citing(cl, con, args, write, compare=False):
    works = load_works()
    started = datetime.now().isoformat(timespec="seconds")
    tot_new = tot_seen = 0
    for a in args:
        doi = resolve_cited(a, con)
        w, rows = citing(cl, doi, works)
        report(doi, w, rows)
        out = os.path.join(CACHE, doi.replace("/", "_") + ".citing.csv")
        with open(out, "w", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=["title", "year", "authors", "doi", "how", "similarity"])
            wr.writeheader(); wr.writerows(rows)
        if compare:
            compare_pop(con, doi, rows)
        if write:
            pairs = [(doi, r["doi"], r["how"]) for r in rows
                     if r["doi"] and r["doi"] != doi]
            n, s = record_edges(con, pairs, SOURCE)
            tot_new += n; tot_seen += s
    if write:
        log_run(con, SOURCE, started, datetime.now().isoformat(timespec="seconds"),
                tot_new, tot_seen, note=f"serpapi, {len(args)} work(s)")
        print(f"\nwritten: {tot_seen} edges, {tot_new} new (source {SOURCE})")


# ---------------------------------------------------------------- poller entry point

def write_count(con, doi, w):
    today = date.today().isoformat()
    con.execute(
        "INSERT INTO source_count (cited_doi, source, count, as_of, method, matched_by, recorded) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(cited_doi, source) DO UPDATE SET "
        "count=excluded.count, as_of=excluded.as_of, method=excluded.method, "
        "matched_by=excluded.matched_by, recorded=excluded.recorded",
        (doi, SOURCE, w["count"], today, "serpapi", w["matched_by"], today))
    con.commit()


def poll(con, max_searches=None):
    """Incremental harvest for poller.py / harvest.py: returns edge triples.

    1. Refresh every work's Scholar count (about 8 searches for ~150 works).
    2. Fetch citing works ONLY for works whose count went up since the count
       stored in source_count (or that are new to it).
    A work's new count is stored only after its citing works were fetched, so
    a run that stops at the search cap leaves the rest to be retried next time.
    Never reads the response cache: a poll must see Scholar as it is today.
    """
    cap = max_searches or int(os.environ.get("SERPAPI_MAX_SEARCHES", "60"))
    cl = Client(cap, refresh=True)
    prev = {r[0]: r[1] for r in con.execute(
        "SELECT cited_doi, count FROM source_count WHERE source=?", (SOURCE,))}
    cmd_counts(cl, con, write=False)
    today = date.today().isoformat()
    works = load_works()
    fresh = {d: w for d, w in works.items() if w["as_of"] == today and w.get("cites_id")}
    grew = [d for d, w in fresh.items() if w["count"] > prev.get(d, 0)]
    print(f"{len(grew)} work(s) with new Scholar citations: {', '.join(grew) or '-'}")
    pairs = []
    try:
        for doi in grew:
            _, rows = citing(cl, doi, works)
            pairs += [(doi, r["doi"], r["how"]) for r in rows if r["doi"] and r["doi"] != doi]
            write_count(con, doi, fresh[doi])
    except Budget as e:
        print(f"stopped early: {e}; the rest wait for the next run")
    for doi, w in fresh.items():          # unchanged or lower: just refresh the count
        if doi not in grew:
            write_count(con, doi, w)
    print(f"searches used: {cl.used} (cap {cl.max})")
    return pairs


# ---------------------------------------------------------------- comparison

def pop_file(doi):
    for name in (doi.replace("/", "_"), doi.split("/", 1)[-1]):
        p = os.path.join(POP_DIR, name + ".csv")
        if os.path.exists(p):
            return p
    return None

def compare_pop(con, doi, rows):
    """Two views: titles against the PoP CSV, DOIs against the db's Scholar edges."""
    print(f"  compare with PoP:")
    p = pop_file(doi)
    if p:
        pop = [r.get("Title", "") for r in csv.DictReader(open(p, encoding="utf-8-sig"))]
        ser = [r["title"] for r in rows]
        def found(t, pool):
            return any(similar(t, x) >= MIN_SIM for x in pool)
        only_pop = [t for t in pop if t and not found(t, ser)]
        only_ser = [t for t in ser if t and not found(t, pop)]
        print(f"    titles: PoP {len(pop)}, SerpApi {len(ser)}, "
              f"in both {len(ser) - len(only_ser)}, PoP only {len(only_pop)}, "
              f"SerpApi only {len(only_ser)}   ({os.path.basename(p)}, "
              f"exported {date.fromtimestamp(os.path.getmtime(p))})")
        for t in only_pop:
            print(f"      PoP only:     {t[:70]}")
        for t in only_ser:
            print(f"      SerpApi only: {t[:70]}")
    else:
        print(f"    no PoP export in scholar-citing/ for {doi}")
    db = {r[0] for r in con.execute(
        "SELECT citing_doi FROM edge_source WHERE cited_doi=? AND source=?",
        (doi, POP_SOURCE))}
    ser = {r["doi"] for r in rows if r["doi"] and r["doi"] != doi}
    print(f"    DOIs:   db (PoP) {len(db)}, SerpApi {len(ser)}, in both {len(db & ser)}, "
          f"db only {len(db - ser)}, SerpApi only {len(ser - db)}")
    for d in sorted(db - ser):
        print(f"      db only:      {d}")
    for d in sorted(ser - db):
        print(f"      SerpApi only: {d}")


# ---------------------------------------------------------------- account

def cmd_account(cl):
    url = "https://serpapi.com/account.json?" + urllib.parse.urlencode({"api_key": cl.key})
    a = json.loads(urllib.request.urlopen(url, timeout=30).read().decode())
    for k in ("plan_name", "searches_per_month", "this_month_usage", "plan_searches_left",
              "total_searches_left", "account_rate_limit_per_hour", "last_hour_searches"):
        if k in a:
            print(f"  {k:<28} {a[k]}")


def main():
    argv = sys.argv[1:]
    write, refresh = "--write" in argv, "--refresh" in argv
    cap = 25
    if "--max-searches" in argv:
        cap = int(argv[argv.index("--max-searches") + 1])
        argv = argv[:argv.index("--max-searches")] + argv[argv.index("--max-searches") + 2:]
    args = [a for a in argv if not a.startswith("--")]
    if not args:
        print(__doc__); return
    cmd, rest = args[0], args[1:]
    cl = Client(cap, refresh)
    con = connect()
    try:
        if cmd == "account":
            cmd_account(cl)
        elif cmd == "counts":
            cmd_counts(cl, con, write)
        elif cmd in ("citing", "compare"):
            if not rest:
                raise SystemExit(f"{cmd}: give at least one DOI or suffix")
            cmd_citing(cl, con, rest, write, compare=(cmd == "compare"))
        else:
            raise SystemExit(f"unknown command {cmd!r}; run with no arguments for help")
    except Budget as e:
        print(f"\nstopped: {e}")
    finally:
        if cmd != "account":
            print(f"\nsearches used this run: {cl.used} (cap {cl.max}); from cache: {cl.cached}"
                  + ("" if write else "   [nothing written to citations.db]"))

if __name__ == "__main__":
    main()
