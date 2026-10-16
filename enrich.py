#!/usr/bin/env python3
"""Tier 2 — look up metadata for citing DOIs.

Crossref first (it registers the journal articles and preprints that cite
datasets), DataCite as fallback (datasets, software, some repositories). Both
are free and need no key; Crossref's polite pool just wants a mailto.

Only DOIs not already in `work` are fetched, and failures are recorded so a
dead DOI is not re-queried on every run. `--refresh` overrides both.

Usage:
    python3 enrich.py              # fill gaps
    python3 enrich.py --refresh    # re-fetch everything
"""
import html, json, re, sys, time, urllib.request, urllib.error, urllib.parse
from datetime import date
from citations import connect, norm_doi

UA = "astera-data-citations/1.0 (mailto:alex.wade@astera.org)"

def _get(url, timeout=40, retries=3):
    for a in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                time.sleep(2 ** (a + 2)); continue
            if a == retries - 1: return None
        except Exception:
            if a == retries - 1: return None
            time.sleep(2 ** a)
    return None

def clean_text(s):
    """Crossref titles carry inline markup — <i>k</i>-mer, <sub>2</sub>, MathML.
    Strip tags rather than pass them through: the widget escapes what it renders
    (it must, or a title becomes an injection vector), so any surviving markup
    shows up literally as `<i>k</i>`. Entities are unescaped after stripping."""
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", "", str(s))
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()

def _first(v, key=None):
    """Crossref returns most title-ish fields as lists, sometimes of dicts.
    Reduce to a plain string — binding a list to SQLite raises."""
    if not v:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, list):
        v = v[0] if v else ""
    if isinstance(v, dict):
        v = v.get(key or "name", "")
    return clean_text(v)

def from_crossref(doi):
    d = _get("https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
             + "?mailto=alex.wade@astera.org")
    if not d or d.get("status") != "ok":
        return None
    m = d["message"]
    authors = [{"family": a.get("family", ""), "given": a.get("given", ""),
                "orcid": (a.get("ORCID") or "").replace("http://orcid.org/", "")
                                               .replace("https://orcid.org/", "")}
               for a in (m.get("author") or [])]
    parts = ((m.get("issued") or {}).get("date-parts") or [[None]])[0]
    return {
        "title": _first(m.get("title")),
        "container": _first(m.get("container-title")) or _first(m.get("institution"), "name")
                     or clean_text(m.get("publisher")),
        "year": parts[0] if parts and parts[0] else None,
        "published": "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts)) if parts and parts[0] else None,
        "type": m.get("type"),
        "authors": json.dumps(authors, ensure_ascii=False),
        "url": m.get("URL") or ("https://doi.org/" + doi),
        "meta_source": "crossref",
    }

def from_datacite(doi):
    d = _get("https://api.datacite.org/dois/" + urllib.parse.quote(doi, safe=""))
    if not d:
        return None
    a = d["data"]["attributes"]
    authors = [{"family": c.get("familyName", "") or c.get("name", ""),
                "given": c.get("givenName", ""),
                "orcid": next((n.get("nameIdentifier", "").rsplit("/", 1)[-1]
                               for n in (c.get("nameIdentifiers") or [])
                               if (n.get("nameIdentifierScheme") or "").upper() == "ORCID"), "")}
               for c in (a.get("creators") or [])]
    pub = a.get("publisher")
    return {
        "title": clean_text((a.get("titles") or [{}])[0].get("title")),
        "container": (pub.get("name") if isinstance(pub, dict) else pub) or "",
        "year": a.get("publicationYear"),
        "published": str(a.get("published") or "")[:10] or None,
        "type": (a.get("types") or {}).get("resourceTypeGeneral"),
        "authors": json.dumps(authors, ensure_ascii=False),
        "url": a.get("url") or ("https://doi.org/" + doi),
        "meta_source": "datacite",
    }

def main(refresh=False, include_cited=True):
    """`work` is keyed by DOI without caring which side of an edge it sits on,
    so the cited Arcadia/Radial DOIs are enriched by the same path. That is what
    lets a listing (or the demo's picker) show titles rather than bare DOIs."""
    con = connect()
    where = "" if refresh else "WHERE w.doi IS NULL OR (w.title IS NULL AND w.lookup_failed = 0)"
    todo = [r[0] for r in con.execute(
        "SELECT DISTINCT e.citing_doi FROM edge e LEFT JOIN work w ON w.doi = e.citing_doi " + where)]
    if include_cited:
        todo += [r[0] for r in con.execute(
            "SELECT DISTINCT e.cited_doi FROM edge e LEFT JOIN work w ON w.doi = e.cited_doi " + where)]
    todo = sorted(set(todo))
    print(f"{len(todo)} citing DOIs to look up")
    ok = failed = 0
    for i, doi in enumerate(todo, 1):
        meta = from_crossref(doi) or from_datacite(doi)
        if meta:
            con.execute(
                "INSERT INTO work (doi,title,container,year,published,type,authors,url,meta_source,fetched,lookup_failed) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,0) ON CONFLICT(doi) DO UPDATE SET "
                "title=excluded.title, container=excluded.container, year=excluded.year, "
                "published=excluded.published, type=excluded.type, authors=excluded.authors, "
                "url=excluded.url, meta_source=excluded.meta_source, fetched=excluded.fetched, lookup_failed=0",
                (doi, meta["title"], meta["container"], meta["year"], meta["published"],
                 meta["type"], meta["authors"], meta["url"], meta["meta_source"], date.today().isoformat()))
            ok += 1
        else:
            con.execute("INSERT INTO work (doi, fetched, lookup_failed) VALUES (?,?,1) "
                        "ON CONFLICT(doi) DO UPDATE SET lookup_failed=1, fetched=excluded.fetched",
                        (doi, date.today().isoformat()))
            failed += 1
            print(f"    no metadata: {doi}")
        if i % 20 == 0:
            con.commit(); print(f"    …{i}/{len(todo)}", flush=True)
        time.sleep(0.12)
    con.commit()
    by = dict(con.execute("SELECT meta_source, COUNT(*) FROM work WHERE title IS NOT NULL GROUP BY 1"))
    print(f"\nresolved {ok}, failed {failed}")
    print("by source:", by)
    con.close()

if __name__ == "__main__":
    main(refresh="--refresh" in sys.argv)
