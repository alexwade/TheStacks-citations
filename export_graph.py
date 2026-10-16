#!/usr/bin/env python3
"""Export the citation store as a graph for graph.html.

Nodes are works, edges are citations. Every edge carries a `kind`:
    intra — the citing work is an Arcadia/Radial DOI (the corpus citing itself)
    extra — the citing work is a third party

A node can be both cited and citing, so its role is recorded as a set of flags
rather than a single type: filtering by edge kind has to be able to drop a node
entirely once nothing points at or from it.

Nodes are version-clustered the same way the widget's export is (work_cluster,
built by cluster.py): one node per WORK, not per DOI. Without it the graph
disagrees with the widget -- five eLife DOIs would stand as five nodes with
five edges where there is one citing paper.

Usage:  python3 export_graph.py [out.json]
"""
import json
import sys
from collections import defaultdict

from citations import connect, is_own

OUT = sys.argv[1] if len(sys.argv) > 1 else "graph.json"


def main():
    con = connect()

    # doi -> representative DOI; absent means the work has only one DOI
    cl = {r[0]: r[1] for r in con.execute("SELECT doi, cluster_id FROM work_cluster")}
    rep = lambda d: cl.get(d, d)
    members = defaultdict(set)
    for d, r in cl.items():
        members[r].add(d)

    titles = {r[0]: (r[1] or "") for r in
              con.execute("SELECT doi, title FROM work WHERE title IS NOT NULL")}
    years = {r[0]: r[1] for r in
             con.execute("SELECT doi, year FROM work WHERE year IS NOT NULL")}

    # source attribution per edge, so the graph can show provenance on hover
    srcs = defaultdict(set)
    for cited, citing, s in con.execute(
            "SELECT cited_doi, citing_doi, source FROM edge_source"):
        srcs[(rep(cited), rep(citing))].add(s)

    # collapse to work-level pairs first, so a paper cited as preprint AND as
    # journal article contributes one edge rather than two
    pairs, seen = set(), set()
    for cited, citing in con.execute("SELECT cited_doi, citing_doi FROM edge"):
        pairs.add((rep(cited), rep(citing)))
    edges = []
    for cited, citing in sorted(pairs):
        kind = "intra" if is_own(citing) else "extra"
        edges.append({"source": citing, "target": cited, "kind": kind,
                      "sources": sorted(srcs.get((cited, citing), []))})
        seen.add(cited)
        seen.add(citing)

    deg_in = defaultdict(int)     # times cited within this graph
    deg_out = defaultdict(int)    # times citing within this graph
    for e in edges:
        deg_in[e["target"]] += 1
        deg_out[e["source"]] += 1

    nodes = []
    for doi in sorted(seen):
        nodes.append({
            "id": doi,
            "title": titles.get(doi, ""),
            "year": years.get(doi),
            "corpus": bool(is_own(doi)),      # an Arcadia/Radial work
            "cited_by": deg_in[doi],
            "cites": deg_out[doi],
            # other DOIs this node stands for, so the collapse is inspectable
            "versions": sorted(members.get(doi, set()) | {doi}),
        })

    data = {"nodes": nodes, "edges": edges}
    with open(OUT, "w") as f:
        json.dump(data, f, indent=1)

    intra = sum(1 for e in edges if e["kind"] == "intra")
    print(f"nodes {len(nodes)}  edges {len(edges)}  (intra {intra}, extra {len(edges)-intra})")
    print(f"  corpus nodes   : {sum(1 for n in nodes if n['corpus'])}")
    print(f"  external nodes : {sum(1 for n in nodes if not n['corpus'])}")
    raw = con.execute("SELECT COUNT(*) FROM edge").fetchone()[0]
    print(f"  raw edges {raw} -> {len(edges)} after version clustering")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
