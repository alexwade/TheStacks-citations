#!/usr/bin/env python3
"""Tier 3a — emit static JSON the widget can fetch.

One file per cited WORK, plus an alias file for every other DOI that belongs to
that work, plus an index. Static files rather than an API because The Stacks
pages are served statically: a JSON file on the same origin (or any CORS-enabled
bucket) needs no server, no database at request time, and no availability risk
beyond the CDN already serving the page.

Filenames replace `/` with `_`, so `10.57844/arcadia-9b6j-q683` becomes
`10.57844_arcadia-9b6j-q683.json` — the widget applies the same rule.

VERSIONS (see cluster.py and the work_cluster table):

  cited side   Radial mints a concept DOI plus one per version. Citations to
               any version belong to one work, so their edges are unioned, and
               an identical file is written under EVERY member DOI. A reader
               landing on any version page gets the work's full citation list,
               and the widget needs no version logic of its own — which matters
               because once it is embedded in The Stacks it is the hardest
               piece to change.

  citing side  The same paper cited as a bioRxiv preprint, as the journal
               article, and as eLife .1/.2/.3 is ONE citing work and appears
               once. The most recent version is displayed (the cluster
               representative); the DOIs it subsumes travel in `also_as` so the
               collapse is auditable rather than silent, and `sources` is the
               union across all of them — provenance is merged, not dropped.

Usage:  python3 export.py [outdir]     (default: data/)
"""
import json, os, sys
from datetime import date
from citations import connect, norm_doi

def fname(doi):
    return norm_doi(doi).replace("/", "_") + ".json"

def main(outdir="data"):
    con = connect()
    os.makedirs(outdir, exist_ok=True)

    # doi -> representative. Absent from the table means a singleton cluster.
    cl = {r["doi"]: r["cluster_id"]
          for r in con.execute("SELECT doi, cluster_id FROM work_cluster")}
    members = {}
    for d, rep in cl.items():
        members.setdefault(rep, set()).add(d)
    def rep_of(d):
        return cl.get(d, d)

    # Group every edge by (cited work, citing work) rather than (DOI, DOI).
    works = {}
    for r in con.execute("""
        SELECT e.cited_doi, e.citing_doi, w.title, w.container, w.year, w.published,
               w.type, w.authors, w.url,
               (SELECT GROUP_CONCAT(source, ',') FROM edge_source s
                 WHERE s.cited_doi=e.cited_doi AND s.citing_doi=e.citing_doi) AS sources
        FROM edge e LEFT JOIN work w ON w.doi = e.citing_doi
    """):
        cw, gw = rep_of(r["cited_doi"]), rep_of(r["citing_doi"])
        slot = works.setdefault(cw, {}).setdefault(gw, {
            "doi": gw, "title": "", "container": "", "year": None, "type": "",
            "authors": [], "url": "", "sources": set(), "also_as": set()})
        if r["citing_doi"] != gw:
            slot["also_as"].add(r["citing_doi"])
        if r["sources"]:
            slot["sources"].update(s for s in r["sources"].split(",") if s)
        # metadata comes from the representative's own row where we have it
        if r["citing_doi"] == gw:
            slot.update({"title": r["title"] or "", "container": r["container"] or "",
                         "year": r["year"], "type": r["type"] or "",
                         "authors": json.loads(r["authors"]) if r["authors"] else [],
                         "url": r["url"] or ("https://doi.org/" + gw)})

    # A representative that is itself only reachable through a member DOI (the
    # cluster rep was never a citing_doi for this work) still needs metadata.
    for cw, cites in works.items():
        for gw, slot in cites.items():
            if slot["title"]:
                continue
            m = con.execute("SELECT title, container, year, type, authors, url "
                            "FROM work WHERE doi=?", (gw,)).fetchone()
            if m:
                slot.update({"title": m["title"] or "", "container": m["container"] or "",
                             "year": m["year"], "type": m["type"] or "",
                             "authors": json.loads(m["authors"]) if m["authors"] else [],
                             "url": m["url"] or ("https://doi.org/" + gw)})
            else:
                slot["url"] = slot["url"] or ("https://doi.org/" + gw)

    index, written, aliases = {}, 0, 0
    for cw, cites in sorted(works.items()):
        rows = sorted(cites.values(),
                      key=lambda s: (-(s["year"] or 0), s["title"]))
        for s in rows:
            s["sources"] = sorted(s["sources"])
            s["also_as"] = sorted(s["also_as"])

        group = sorted(members.get(cw, {cw}) | {cw})
        payload = {"doi": cw, "count": len(rows),
                   "generated": date.today().isoformat(),
                   # every DOI this file answers for, so a consumer can tell
                   # that a version page is being served the work's record
                   "versions": group,
                   "citations": rows}

        for member in group:
            with open(os.path.join(outdir, fname(member)), "w") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            aliases += 1
        written += 1

        t = con.execute("SELECT title, year FROM work WHERE doi=?", (cw,)).fetchone()
        index[cw] = {"count": len(rows), "versions": group,
                     "title": (t["title"] if t else "") or "",
                     "year": (t["year"] if t else None)}

    with open(os.path.join(outdir, "index.json"), "w") as f:
        json.dump({"generated": date.today().isoformat(),
                   "total_cited_works": len(index),
                   "total_citations": sum(v["count"] for v in index.values()),
                   "works": index}, f, ensure_ascii=False, indent=1)

    raw = con.execute("SELECT COUNT(*) FROM edge").fetchone()[0]
    total = sum(v["count"] for v in index.values())
    print(f"wrote {written} work file(s) + {aliases - written} version alias(es) "
          f"+ index.json to {outdir}/")
    print(f"  {total} citing works across {len(index)} cited works")
    print(f"  {raw} raw edges collapsed to {total} ({raw - total} duplicate assertions)")
    con.close()

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data")
