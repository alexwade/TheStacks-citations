-- Local store of inbound citations to Arcadia (10.57844) and Radial (10.82153) DOIs.
--
-- Three tables, one job each:
--   edge         deduplicated citing->cited pairs. The PK *is* the dedup rule.
--   edge_source  provenance: which source reported an edge, and when.
--   work         enriched metadata for citing DOIs (tier 2).
--
-- Separating edge from edge_source is what lets the same edge arrive from
-- several sources without duplicating it, while still answering "who told us?"

CREATE TABLE IF NOT EXISTS edge (
  cited_doi   TEXT NOT NULL,          -- normalised; an Arcadia/Radial DOI
  citing_doi  TEXT NOT NULL,          -- normalised
  first_seen  TEXT NOT NULL,          -- ISO date this pair first entered the store
  last_seen   TEXT NOT NULL,          -- ISO date it was last confirmed by any source
  PRIMARY KEY (cited_doi, citing_doi)
);

CREATE INDEX IF NOT EXISTS edge_cited ON edge(cited_doi);

CREATE TABLE IF NOT EXISTS edge_source (
  cited_doi   TEXT NOT NULL,
  citing_doi  TEXT NOT NULL,
  source      TEXT NOT NULL,          -- 'opencitations' | 'data-citation-corpus' | 'datacite-events' | 'manual'
  source_ref  TEXT,                   -- source's own id for the assertion (OCI, corpus row id…)
  harvested   TEXT NOT NULL,          -- ISO date of the harvest run
  PRIMARY KEY (cited_doi, citing_doi, source),
  FOREIGN KEY (cited_doi, citing_doi) REFERENCES edge(cited_doi, citing_doi)
);

CREATE TABLE IF NOT EXISTS work (
  doi           TEXT PRIMARY KEY,     -- normalised citing DOI
  title         TEXT,
  container     TEXT,                 -- journal / repository / venue
  year          INTEGER,
  published     TEXT,                 -- full ISO date when known
  type          TEXT,                 -- journal-article, posted-content, …
  authors       TEXT,                 -- JSON array of {family, given, orcid}
  url           TEXT,
  meta_source   TEXT,                 -- 'crossref' | 'datacite' | 'openalex'
  fetched       TEXT,                 -- ISO date of the lookup
  lookup_failed INTEGER DEFAULT 0     -- 1 = tried and failed; avoids re-querying every run
);

-- Harvest bookkeeping, so a run can be incremental rather than full each time.
CREATE TABLE IF NOT EXISTS harvest_run (
  source     TEXT NOT NULL,
  started    TEXT NOT NULL,
  finished   TEXT,
  edges_new  INTEGER DEFAULT 0,
  edges_seen INTEGER DEFAULT 0,
  note       TEXT,
  PRIMARY KEY (source, started)
);

-- Reported citation COUNTS from sources that give a number but not the edges.
--
-- Google Scholar is the motivating case: Publish or Perish exports one row per
-- cited work with a `Cites` total and no citing identifiers at all, so there is
-- nothing to put in `edge`. Discarding the number would lose the single largest
-- coverage signal in the comparison; forcing it into `edge` would invent edges
-- that were never observed. It gets its own table instead.
--
-- Counts here are NOT comparable to COUNT(*) on `edge`: an edge is an observed
-- citing work, a count is a source's assertion about how many exist.
CREATE TABLE IF NOT EXISTS source_count (
  cited_doi   TEXT NOT NULL,
  source      TEXT NOT NULL,          -- 'google-scholar', …
  count       INTEGER NOT NULL,
  as_of       TEXT,                   -- when the source reported it
  method      TEXT,                   -- how it was obtained, e.g. 'publish-or-perish'
  matched_by  TEXT,                   -- how the row was tied to our DOI: 'url-slug' | 'title'
  recorded    TEXT NOT NULL,          -- ISO date of this import
  PRIMARY KEY (cited_doi, source)
);

-- Version clustering: several DOIs, one intellectual work.
--
-- Two different problems, same table:
--   CITED side  -- Radial mints a concept DOI plus one DOI per version, joined
--                  by DataCite IsVersionOf/HasVersion. Citations to any version
--                  belong to the work, so the widget must aggregate them.
--   CITING side -- the same paper is cited as a bioRxiv preprint, as the
--                  journal version, and (for eLife) as .1/.2/.3 reviewed
--                  preprints. Each is a real, separately observed assertion,
--                  but it is ONE citing work and must count once.
--
-- `edge` is deliberately left alone. It records what sources actually said,
-- and five eLife DOIs really were five separate assertions; collapsing them
-- there would destroy provenance and make re-harvesting non-idempotent.
-- Clustering is applied on the way OUT, in export.py.
--
-- `method` records which signal justified the merge, because they are not
-- equally trustworthy: 'datacite-relation' is authoritative, 'openalex-work'
-- is reliable, 'title+stem' and 'title+author' are heuristics. Citing-side
-- relations frequently cannot be known -- a bioRxiv DOI carries no pointer to
-- the journal version -- so a best guess is accepted there by design.
CREATE TABLE IF NOT EXISTS work_cluster (
  doi        TEXT PRIMARY KEY,     -- normalised; member of the cluster
  cluster_id TEXT NOT NULL,        -- the representative DOI for the group
  method     TEXT NOT NULL,        -- datacite-relation | openalex-work | title+stem | title+author
  confidence TEXT NOT NULL,        -- authoritative | high | heuristic
  built      TEXT NOT NULL         -- ISO date this clustering was computed
);

CREATE INDEX IF NOT EXISTS work_cluster_cid ON work_cluster(cluster_id);

-- Adaptive polling schedule, one row per source.
--
-- Sources do not deserve equal attention. OpenAlex produced 3 new edges last
-- week; datacite-events has produced zero stored claims in its entire history;
-- the Data Citation Corpus updates in monthly batches. Polling all of them on
-- one fixed weekly timer wastes thousands of API requests on sources that had
-- nothing to say, and under-polls the one that did.
--
-- So each source carries its own interval, which moves with observed yield:
-- a run that finds new edges contracts it toward min_days, a run that finds
-- nothing expands it toward max_days. The bounds stop the feedback loop from
-- running away in either direction -- without max_days a quiet source drifts
-- to never, and a source that is quiet for six months may still be the one
-- that reports the next citation.
--
-- `consecutive_empty` is kept separately from the interval because it is the
-- honest record of yield; the interval is a decision derived from it, and the
-- two should not be conflated when reporting why a source is being skipped.
CREATE TABLE IF NOT EXISTS source_schedule (
  source            TEXT PRIMARY KEY,
  interval_days     REAL NOT NULL,     -- current wait, adapts with yield
  min_days          REAL NOT NULL,
  max_days          REAL NOT NULL,
  last_run          TEXT,              -- ISO datetime of the last poll
  next_due          TEXT,              -- ISO date; NULL means due now
  consecutive_empty INTEGER DEFAULT 0, -- runs in a row that found nothing new
  total_runs        INTEGER DEFAULT 0,
  total_new         INTEGER DEFAULT 0, -- lifetime new edges attributed here
  updated           TEXT
);

-- Per-source, per-DOI harvest state, for incremental polling.
--
-- Most sources were asked the full question for every DOI on every run. Where
-- a source can answer "what is new since <date>" (Europe PMC's index date) or
-- exposes a cheap change signal (OpenAlex's cited_by_count), the harvester asks
-- only that, and falls back to a full query for a DOI that is new or whose last
-- full query is older than FULL_EVERY_DAYS. Full queries are what catch records
-- that change without a new index date (corrected references, merged works), so
-- they are spread across runs by DOI rather than done all at once.
CREATE TABLE IF NOT EXISTS harvest_state (
  source        TEXT NOT NULL,
  doi           TEXT NOT NULL,        -- our cited DOI
  last_checked  TEXT,                 -- ISO date of the last successful query
  last_full     TEXT,                 -- ISO date of the last full (non-incremental) query
  ext_id        TEXT,                 -- the source's own id for the work (OpenAlex W…)
  ext_count     INTEGER,              -- the source's citation count at last full query
  PRIMARY KEY (source, doi)
);
