#!/usr/bin/env python3
"""Group DOIs that are versions of one work, and pick a DOI to display.

Rebuilt from scratch each run (it is derived data), writing to `work_cluster`.
Four signals, applied strongest first:

  1. datacite-relation (authoritative) -- IsVersionOf / HasVersion /
     IsNewVersionOf / IsPreviousVersionOf / IsIdenticalTo / IsVariantFormOf
     between our own DOIs. This is the cited side: Radial mints a concept DOI
     plus one per version. DataCite states the relation outright, so no
     guessing is involved.

  2. openalex-work (high) -- two citing DOIs that resolve to the same OpenAlex
     work id. This catches preprint -> journal, which nothing in the DOI string
     reveals: 10.1101/2025.10.21.683652 and 10.7554/elife.109644.3 are one work
     and share W4415441642.

  3. title+stem (heuristic) -- same normalised title AND a shared DOI stem,
     e.g. 10.7554/elife.109644{,.1,.2,.3}. OpenAlex does NOT cluster eLife's
     reviewed-preprint versions (.1 and .2 each get their own work id), so
     signal 2 alone leaves them split.

  4. title+author (heuristic) -- same (or near-same) title plus a shared first
     author family name, for preprint/journal pairs OpenAlex has not linked.
     Title alone is not enough: distinct works do share short titles.

Citing-side version relations are usually NOT knowable -- a bioRxiv DOI carries
no pointer to the journal version, and DOI patterns cannot be trusted to imply
one -- so signals 3 and 4 are accepted as best guesses rather than held to the
standard of signal 1.

REPRESENTATIVE: the most recent publication in the cluster, which is what the
widget displays. Ties break toward the version of record (journal-article over
posted-content), then the highest version suffix, then the DOI itself so the
choice is stable across runs.

    python3 cluster.py                 # rebuild, report what changed
    python3 cluster.py --no-openalex   # skip network; signals 1,3,4 only
"""
import difflib, json, re, sys, time, urllib.error, urllib.parse, urllib.request
from collections import defaultdict
from datetime import date

from citations import connect, norm_doi, is_own

MAILTO = "alex.wade@astera.org"
UA = {"User-Agent": f"astera-data-citations/1.0 (mailto:{MAILTO})"}
VER_RELATIONS = {"isversionof", "hasversion", "isnewversionof",
                 "ispreviousversionof", "isidenticalto", "isvariantformof"}
TITLE_RATIO = 0.95          # 'Analysis of Amblyomma...' preprint vs journal = 0.996


# ---------------------------------------------------------------- union-find
class Union:
    def __init__(self):
        self.parent = {}
        self.why = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b, method, confidence):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        self.parent[ra] = rb
        # the weakest signal used to build a cluster is the one that describes it
        rank = {"authoritative": 0, "high": 1, "heuristic": 2}
        for d in (a, b):
            prev = self.why.get(d)
            if prev is None or rank[confidence] > rank[prev[1]]:
                self.why[d] = (method, confidence)
        return True

    def groups(self):
        g = defaultdict(set)
        for d in self.parent:
            g[self.find(d)].add(d)
        return g


# ------------------------------------------------------------------ helpers
def ntitle(t):
    t = re.sub(r"[^a-z0-9]+", " ", (t or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def stem(doi):
    """DOI with a trailing numeric VERSION segment removed, if it has one.

    10.7554/elife.109644.2 -> 10.7554/elife.109644

    A naive r"\.\d+$" is wrong: it also eats the article number itself,
    turning 10.7554/elife.109644 into 10.7554/elife. Two guards -- the segment
    must be short (versions are .1/.2/.3, not .109644) and what remains must
    still carry a digit in its suffix, which an article number does and a bare
    publisher token does not. Only ever used alongside a title match; plenty of
    legitimate DOIs end in a dotted number, so this must never cluster alone.
    """
    m = re.match(r"^(.*?)\.(\d{1,3})$", doi or "")
    if not m:
        return doi or ""
    head = m.group(1)
    tail = head.split("/", 1)[-1] if "/" in head else head
    return head if any(c.isdigit() for c in tail) else (doi or "")


def first_author(authors_json):
    try:
        a = json.loads(authors_json or "[]")
        return (a[0].get("family") or "").lower() if a else ""
    except Exception:
        return ""


def get_json(url, timeout=30):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None


# ------------------------------------------------------- signal 1: DataCite
def datacite_versions(dois, u, log, concepts):
    """Version relations between our own DOIs, straight from DataCite.

    Also records which DOI is the CONCEPT of each group -- the one versions
    point at with IsVersionOf, equivalently the one asserting HasVersion. That
    is the stable identity of the work, and is used to pick the representative
    for cited clusters.
    """
    hits = 0
    for d in sorted(dois):
        rec = get_json(f"https://api.datacite.org/dois/{urllib.parse.quote(d, safe='')}")
        time.sleep(0.2)
        if not rec:
            continue
        for ri in (rec.get("data", {}).get("attributes", {}).get("relatedIdentifiers") or []):
            if (ri.get("relationType") or "").lower() not in VER_RELATIONS:
                continue
            if (ri.get("relatedIdentifierType") or "").upper() != "DOI":
                continue
            other = norm_doi(ri.get("relatedIdentifier"))
            if not other:
                continue
            rel = (ri.get("relationType") or "").lower()
            if rel == "hasversion":
                concepts.add(d)              # d is the concept, other a version
            elif rel == "isversionof":
                concepts.add(other)          # other is the concept
            if u.union(d, other, "datacite-relation", "authoritative"):
                hits += 1
                log.append(f"    datacite: {d} ~ {other}")
    return hits


# ------------------------------------------------------- signal 2: OpenAlex
def openalex_works(dois, u, log):
    """Cluster citing DOIs that resolve to the same OpenAlex work id."""
    by_work = defaultdict(list)
    for d in sorted(dois):
        rec = get_json(f"https://api.openalex.org/works/https://doi.org/"
                       f"{urllib.parse.quote(d, safe='/')}?mailto={MAILTO}")
        time.sleep(0.12)
        if rec and rec.get("id"):
            by_work[rec["id"]].append(d)
    hits = 0
    for wid, members in by_work.items():
        for other in members[1:]:
            if u.union(members[0], other, "openalex-work", "high"):
                hits += 1
                log.append(f"    openalex: {members[0]} ~ {other}  ({wid.rsplit('/', 1)[-1]})")
    return hits


# ------------------------------------------- signals 3 & 4: title heuristics
def title_signals(works, u, log):
    """works: {doi: (title, first_author_family)}"""
    hits = 0
    by_title = defaultdict(list)
    for d, (t, _) in works.items():
        if t:
            by_title[t].append(d)

    # exact title + shared DOI stem, or + shared first author
    for t, members in by_title.items():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if stem(a) == stem(b) and stem(a) != a:
                    method = "title+stem"
                elif works[a][1] and works[a][1] == works[b][1]:
                    method = "title+author"
                else:
                    continue
                if u.union(a, b, method, "heuristic"):
                    hits += 1
                    log.append(f"    {method}: {a} ~ {b}")

    # near-identical titles (preprint vs journal often differ by a word)
    titles = [t for t in by_title if len(t) > 25]
    for i, a in enumerate(titles):
        for b in titles[i + 1:]:
            if difflib.SequenceMatcher(None, a, b).ratio() < TITLE_RATIO:
                continue
            for da in by_title[a]:
                for db in by_title[b]:
                    if works[da][1] and works[da][1] == works[db][1]:
                        if u.union(da, db, "title+author", "heuristic"):
                            hits += 1
                            log.append(f"    title~author: {da} ~ {db}")
    return hits


# ------------------------------------------------------------ representative
def pick_representative(members, meta, concepts=frozenset()):
    """The DOI that stands for the cluster.

    CITED clusters resolve to the concept DOI where DataCite names one. It is
    the work's stable identity and, unlike a date, it does not move: every
    Radial version carries the same year, so a date-based pick flipped from
    jkxj-tw08 to nptr-qp17 the moment enrichment filled in the siblings'
    metadata and broke the tie differently. The representative is a key --
    index.json is keyed on it -- so churn there is worse than a slightly stale
    choice. Readers are unaffected either way: export.py writes the work's file
    under every member DOI.

    CITING clusters have no concept DOI (a bioRxiv preprint carries no pointer
    to its journal version), so they take the most recent publication, as
    asked. Ties break toward the version of record, then toward the
    version-agnostic DOI, then the DOI itself -- deterministic rather than
    dependent on set ordering.
    """
    named = [d for d in members if d in concepts]
    if named:
        members = named

    def key(d):
        m = meta.get(d) or {}
        pub = m.get("published") or (f"{m['year']}-12-31" if m.get("year") else "")
        vor = 1 if (m.get("type") or "") == "journal-article" else 0
        # On a date tie prefer the version-agnostic DOI: 10.7554/elife.109644
        # always resolves to the newest version, while .3 pins to one snapshot.
        versioned = stem(d) != d
        vnum = int(re.search(r"\.(\d{1,3})$", d).group(1)) if versioned else 0
        return (pub, vor, 0 if versioned else 1, vnum, d)
    return max(members, key=key)


# -------------------------------------------------------------------- build
def main():
    use_oa = "--no-openalex" not in sys.argv
    con = connect()
    today = date.today().isoformat()

    cited = {r[0] for r in con.execute("SELECT DISTINCT cited_doi FROM edge")}
    seed = {norm_doi(l.split()[0]) for l in open("seed_dois.txt")
            if l.strip() and not l.startswith("#")}
    citing = {r[0] for r in con.execute("SELECT DISTINCT citing_doi FROM edge")}
    meta = {r["doi"]: dict(r) for r in con.execute(
        "SELECT doi, title, year, published, type, authors FROM work")}
    works = {d: (ntitle((meta.get(d) or {}).get("title")),
                 first_author((meta.get(d) or {}).get("authors")))
             for d in citing}

    u, log, concepts = Union(), [], set()
    print(f"cited DOIs {len(cited)} (seed {len(seed)})   citing DOIs {len(citing)}\n")

    print("signal 1  datacite-relation (own DOIs)")
    n1 = datacite_versions(seed | cited, u, log, concepts)
    print(f"          {n1} merge(s)")

    n2 = 0
    if use_oa:
        print("signal 2  openalex-work (citing DOIs)")
        n2 = openalex_works(citing, u, log)
        print(f"          {n2} merge(s)")
    else:
        print("signal 2  openalex-work  SKIPPED (--no-openalex)")

    print("signal 3/4  title heuristics (citing DOIs)")
    n3 = title_signals(works, u, log)
    print(f"          {n3} merge(s)")

    for line in log:
        print(line)

    # ---- persist -----------------------------------------------------------
    groups = {k: v for k, v in u.groups().items() if len(v) > 1}
    con.execute("DELETE FROM work_cluster")
    rows, clusters = [], 0
    for members in groups.values():
        rep = pick_representative(members, meta, concepts)
        clusters += 1
        for d in members:
            method, conf = u.why.get(d, ("title+stem", "heuristic"))
            rows.append((d, rep, method, conf, today))
    con.executemany("INSERT OR REPLACE INTO work_cluster "
                    "(doi, cluster_id, method, confidence, built) VALUES (?,?,?,?,?)", rows)
    con.commit()

    print(f"\n{clusters} cluster(s) covering {len(rows)} DOIs")
    for members in sorted(groups.values(), key=len, reverse=True):
        rep = pick_representative(members, meta, concepts)
        side = "CITED " if any(is_own(d) for d in members) else "citing"
        print(f"  [{side}] -> {rep}")
        for d in sorted(members):
            m = meta.get(d) or {}
            mark = "*" if d == rep else " "
            conf = u.why.get(d, ("", ""))[1][:4]
            print(f"     {mark} {d:<34} {str(m.get('published') or m.get('year') or ''):<11}"
                  f" {str(m.get('type') or '')[:15]:<15} {conf}")

    # edge arithmetic, before and after
    raw = con.execute("SELECT COUNT(*) FROM edge").fetchone()[0]
    cl = {r["doi"]: r["cluster_id"] for r in con.execute("SELECT doi, cluster_id FROM work_cluster")}
    pairs = {(cl.get(r[0], r[0]), cl.get(r[1], r[1]))
             for r in con.execute("SELECT cited_doi, citing_doi FROM edge")}
    print(f"\nedges raw {raw}  ->  clustered {len(pairs)}   ({raw - len(pairs)} duplicate assertions)")


if __name__ == "__main__":
    main()
