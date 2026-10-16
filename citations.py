#!/usr/bin/env python3
"""Shared helpers: DOI normalisation and store access.

DOI normalisation is the single most important function here. Every dedup
decision depends on it, and the comparison in FINDINGS.md showed what happens
without it: OpenCitations returns `2511.21476` where the Data Citation Corpus
returns `10.48550/arxiv.2511.21476` — the same work, reported as a difference.
"""
import json, os, re, sqlite3, urllib.parse
from datetime import date

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "citations.db")
OWN_PREFIXES = ("10.57844", "10.82153")      # Arcadia, Radial

def norm_doi(s):
    """Reduce any identifier form to a bare lowercase DOI.

    Handles: full URLs, dx.doi.org, double percent-encoding, `doi:` and
    `arxiv:` scheme prefixes, trailing punctuation, and bare arXiv ids (which
    are promoted to their 10.48550 DOI form so they match Corpus-style values).
    """
    if not s:
        return ""
    s = str(s).strip()
    for _ in range(3):                                  # unwind nested encoding
        u = urllib.parse.unquote(s)
        if u == s:
            break
        s = u
    s = re.sub(r"^https?://(dx\.)?doi\.org/", "", s, flags=re.I)
    s = re.sub(r"^https?://arxiv\.org/abs/", "arxiv:", s, flags=re.I)
    s = re.sub(r"^(doi|info:doi/)\s*:?\s*", "", s, flags=re.I)
    s = s.rstrip(".,;/ ").lower()
    # bioRxiv/medRxiv expose per-view URLs whose path tail gets captured as if
    # it were part of the DOI: 10.1101/2025.08.13.669380.abstract. The canonical
    # DOI is the stem. Left unstripped these never dedupe against the same work
    # reported by another source — exactly what happened with
    # 10.64898/2026.02.27.708593.abstract, already held from OpenAlex without
    # the suffix. Only this closed set is stripped; arbitrary trailing segments
    # are left alone, since plenty of real DOIs end in a dotted token.
    s = re.sub(r"\.(abstract|full|full-text|full\.pdf|supplementary-material|article-info|"
               r"article-metrics|external-links)$", "", s)
    # bare arXiv id -> canonical arXiv DOI, so both forms dedup together
    m = re.fullmatch(r"(?:arxiv:)?(\d{4}\.\d{4,5})(v\d+)?", s)
    if m:
        return "10.48550/arxiv." + m.group(1)
    s = re.sub(r"^arxiv:", "10.48550/arxiv.", s)
    return s

def is_own(doi):
    """True if the DOI belongs to Arcadia or Radial — i.e. can be a cited side."""
    return norm_doi(doi).startswith(OWN_PREFIXES)

def connect(path=DB_PATH, init=True):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if init:
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "schema.sql")) as f:
            con.executescript(f.read())
    return con

def record_edges(con, pairs, source, today=None):
    """Insert (cited, citing, source_ref) triples. Returns (new, seen).

    Dedup happens at two levels: the edge row is created once regardless of how
    many sources report it, and each source's claim is recorded once. Re-running
    a harvest is therefore idempotent apart from bumping `last_seen`.
    """
    today = today or date.today().isoformat()
    new = seen = 0
    for cited, citing, ref in pairs:
        c, g = norm_doi(cited), norm_doi(citing)
        if not c or not g or c == g:
            continue
        # Ask before inserting. Testing first_seen==last_seen afterwards does not
        # work: a second source reporting the same edge on the same day leaves
        # both dates equal, so every same-day corroboration looked "new".
        existed = con.execute(
            "SELECT 1 FROM edge WHERE cited_doi=? AND citing_doi=?", (c, g)).fetchone()
        con.execute(
            "INSERT INTO edge (cited_doi, citing_doi, first_seen, last_seen) "
            "VALUES (?,?,?,?) ON CONFLICT(cited_doi, citing_doi) "
            "DO UPDATE SET last_seen=excluded.last_seen", (c, g, today, today))
        if not existed:
            new += 1
        seen += 1
        con.execute(
            "INSERT INTO edge_source (cited_doi, citing_doi, source, source_ref, harvested) "
            "VALUES (?,?,?,?,?) ON CONFLICT(cited_doi, citing_doi, source) "
            "DO UPDATE SET harvested=excluded.harvested, source_ref=COALESCE(excluded.source_ref, source_ref)",
            (c, g, source, ref, today))
    con.commit()
    return new, seen

def log_run(con, source, started, finished, new, seen, note=""):
    con.execute("INSERT OR REPLACE INTO harvest_run "
                "(source, started, finished, edges_new, edges_seen, note) VALUES (?,?,?,?,?,?)",
                (source, started, finished, new, seen, note))
    con.commit()

def own_dois(con):
    """Every Arcadia/Radial DOI we know to look for citations to.

    Seeded from the cited side of existing edges plus seed_dois.txt, so adding a
    new DOI to the seed file is all that is needed to start tracking it.
    """
    dois = {r[0] for r in con.execute("SELECT DISTINCT cited_doi FROM edge")}
    seed = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed_dois.txt")
    if os.path.exists(seed):
        for line in open(seed):
            line = line.split("#")[0].strip()
            if line:
                dois.add(norm_doi(line))
    return sorted(d for d in dois if is_own(d))
