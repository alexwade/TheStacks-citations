# Data citations for The Stacks

Finds out who cites publications in The Stacks, and shows it on the page.

The Stacks DOIs - Arcadia Science (`10.57844`) and Radial (`10.82153`) - are registered 
with DataCite, which records that a publication exists but not who went on to cite
it. No single index answers that: OpenAlex and OpenCitations read parsed
reference lists, Europe PMC matches DOIs anywhere in full text, the Make Data
Count Data Citation Corpus text-mines data mentions, and Google Scholar sees
things none of them do but has no API. Of the 118 distinct citation edges
currently held, **76 are reported by exactly one source** — so this harvests
all of them, keeps one deduplicated store with provenance per source, and 
publishes a static JSON feed that a small JavaScript widget renders as 
*"Show citing publications"* on a The Stacks page.

Two things to note:  **Counting DOIs is not counting
works** — one paper can be cited by a bioRxiv preprint, a journal article and
three eLife reviewed-preprint versions that are all versions of the same *Work*, 
and one The Stacks pub can be cited under any of its version DOIs — so, edges 
are clustered into **works** before anything is counted or displayed. 
Also **a zero is ambiguous**: a source reporting nothing new looks identical to 
a source that has silently broken, so provenance, per-source health and the 
raw-versus-clustered counts are all kept separate and reported separately.

Day to day it is meant to run itself. `poller.py` is the cron entry point: it
checks DataCite for newly registered publications, polls only the sources whose
turn has come — each on an interval that contracts when it yields and expands
when it does not — and posts a summary to Slack. It invokes no model, so a
quiet week costs nothing. 

Three tiers, each independently runnable:

```
  tier 1  harvest.py   sources ──► citations.db   deduplicated edges + provenance
  tier 2  enrich.py    citing DOIs ──► work table  authors, title, venue, year
          cluster.py   version DOIs ──► work_cluster   one work, several DOIs
  tier 3  export.py    citations.db ──► data/*.json
          widget/      static JSON ──► "Show citing publications" on a page

  the bot poller.py    cron ──► seed, poll what is due, publish, Slack
```

## Quick start

```bash
python3 poller.py --status               # what the bot thinks is due
python3 poller.py --poke                 # the whole cycle, now

# or drive the steps yourself
python3 harvest.py                       # all five live sources
python3 enrich.py                        # fill metadata gaps
python3 cluster.py                       # version clusters — before export
python3 export.py                        # regenerate the static JSON
```

Re-running is safe: harvests are idempotent, and `enrich.py` only fetches DOIs
it has not already resolved (`--refresh` overrides). `cluster.py` must run
before `export.py` — export reads `work_cluster`, and a stale clustering
publishes new edges un-deduplicated.

## Configuration

Everything that varies by machine or is secret lives in `.env` (gitignored);
`.env.example` is the template. A real environment variable of the same name
always overrides the file, so a one-off needs no edit:

```bash
BQ_BILLING_PROJECT=other-project python3 harvest.py data-citation-corpus
python3 config.py            # show what is loaded, secrets redacted
```

| key | what it does |
| --- | --- |
| `SLACK_WEBHOOK_URL` | Incoming Webhook for harvest summaries. **Secret** — Slack scans for leaked URLs and revokes them |
| `SLACK_ENABLED` | `0` mutes posting without removing the URL |
| `BQ_BILLING_PROJECT` | GCP project the corpus queries are billed to |
| `BQ_TABLE` | Fully-qualified corpus table; falls back to `bq_table.txt` |

`config.py` is the only module that parses `.env`. `require()` fails with a
message naming the file and the fix, and never includes the value — a
half-configured webhook must not end up in a log.

## Tier 1 — harvest

Sources are adapters returning `(cited, citing, source_ref)`; the store handles
deduplication, so an adapter never has to ask what is already known.

| Source | Claims | Unique | Notes |
| --- | --- | --- | --- |
| `google-scholar` | 65 | **52** | Manual, via Publish or Perish — see below. Sees every **Arcadia** intra-corpus edge |
| `openalex` | 55 | **21** | Highest yield. `cites:` filter, cursor-paged. Free, no key. Sees **Radial** intra-corpus edges |
| `data-citation-corpus` | 33 | 4 | Live on BigQuery, CC0, monthly release — see below |
| `europepmc` | 21 | 1 | **Full-text** DOI match — finds Data Availability Statements |
| `opencitations` | 19 | 0 | 180 req/min; citing ids arrive as a bundle |
| `datacite-events` | 0 | 0 | So far contributes nothing: its targets were all non-DOI (see below) |

193 source claims collapse to **118 raw edges** across 28 cited DOIs, and those
collapse again to **101 citing works across 25 cited works** once version
clustering is applied (see *Versions*). Counts in this README are as of
2026-10-27; `python3 harvest_report.py` prints the live figures.

**Europe PMC is kept despite low volume** because it works differently from
everything else: it matches the DOI as a literal string anywhere in full text,
not in a parsed reference list. `FINDINGS.md` showed that is where data
citations actually live, so it covers a blind spot the others share by
construction.  This may be superseded by the data-citation-corpus. Worth monitoring. 

**DataCite Events currently contributes nothing.** Every relation it reported
pointed at a non-DOI target — GitHub trees, `research.arcadiascience.com` pub
URLs — which the DOI filter in `looks_like_doi()` now rejects. It is left wired
up because it costs nothing and may start carrying DOI-to-DOI relations, but it
should not be counted on.

**Deduplication** is the `edge` primary key. **Provenance** lives in a separate
`edge_source` row per source, so one edge can be corroborated by several
sources without being stored twice — and the widget can show which index
reported it. Corroboration across the 118 edges:

| sources agreeing | 1 | 2 | 3 | 4 | 5 |
| --- | --- | --- | --- | --- | --- |
| edges | 76 | 18 | 18 | 3 | 3 |

Most edges are reported by exactly one source, which is the argument for
keeping all of them wired up: no source so far is close to a superset of the others.

Add a DOI to `seed_dois.txt` to start tracking it.

## Google Scholar edges (per-work PoP exports)

`import_scholar_edges.py` turns Publish or Perish "Retrieve Citing Works"
exports into edges — the only route to Scholar's citing *works* rather than
just its counts. One file per cited work; the cited DOI comes from the
filename, in either form:

```
scholar-citing/10.57844_arcadia-33b4-4dc5.csv    full DOI, "/" as "_"
scholar-citing/arcadia-33b4-4dc5.csv             just the suffix
```

```bash
python3 import_scholar_edges.py --dry-run
python3 import_scholar_edges.py
```

**Resolution is three-tier**, because Scholar almost never exposes a DOI
(1 of 15 rows in the first real export had one):

1. `doi-in-export` — the DOI column, when populated.
2. `own-corpus` — title matched against our own DataCite records. This tier
   exists because **most of Scholar's citing works for these publications are
   other Stacks publications**: 12 of 15 in the first export. They are DataCite
   DOIs, so a Crossref-first lookup would have missed every one.
3. `crossref-title` — title lookup against Crossref, validated at 12/12 on
   known-good citing works after two fixes: preferring the year Scholar
   reports (a preprint and its published version share a title) and rejecting
   supplementary components (`…s003` DOIs inherit the parent's title).

The tier used is recorded in `edge_source.source_ref`, so title-matched edges
stay distinguishable from DOI-matched ones.

**Intra-corpus citations are kept, not filtered.** A Stacks pub citing another
Stacks pub is a real edge; it is identifiable from the prefix, which is better
than dropping it silently. The importer prints the internal count per file so
the split is visible. Read these as relationship density within the corpus, not
independent impact.

Unresolved rows go to `<file>.unmatched.csv` with their best similarity score.
In the first export the two unresolved rows were Scholar parsing artifacts —
`"The approach"` and `"Salpingoeca rosetta"`, fragments with no year.

### Pipeline state

```bash
python3 scholar_status.py              # what to do next, in which phase
python3 scholar_status.py --worklist   # regenerate SCHOLAR_WORKLIST.md
```

Both fetch steps are manual — PoP is a desktop app and Scholar blocks scripted
access — so the pipeline runs in two phases with bookkeeping in between:

| Phase | PoP action | Produces | Imported by |
| --- | --- | --- | --- |
| **A** base refresh | one query, `source:"The Stacks"` | a citation COUNT per work | `import_scholar.py` → `source_count` |
| **B** per work | `Retrieve Citing Works`, one work at a time | the citing papers | `import_scholar_edges.py` → `edge` |

Phase A decides what is worth chasing in phase B and is how newly seeded DOIs
enter the pipeline; run it after `seed-refresh` adds publications. Note Arcadia
works carry the venue `Astera Institute` and Radial works carry `Radial`, so a
second query is likely needed to cover the `10.82153` prefix.

The agent at `.claude/agents/scholar-importer.md` drives both phases and, more
importantly, triages the unmatched rows — see `SCHOLAR_WORKLIST.md` for the
prioritised backlog.

## Keeping the seed list current

`seed_dois.txt` drives every harvester — `own_dois()` reads it, and a DOI absent
from it is never searched for citations. A new publication that is not in the
list is therefore invisible with no error: the citation count is just quietly
too low.

```bash
python3 check_seed.py            # report what DataCite has that the seed lacks
python3 check_seed.py --apply    # append the 'new' ones, record exclusions
```

**Do not diff-and-append blindly.** On the first run, seven DOIs were missing:
five real publications, one titled `DO NOT CITE - TEST`, and one legacy-format
id (`10.57844/1a71ef4d.4a6730eb`) carrying the same title as a work already
tracked as `arcadia-3w15-6f78`. Adding that last one would have created a
phantom second work and split its citations across two identifiers.

So the script sorts candidates into `new` / `test-record` / `duplicate-title` /
`review` with the evidence for each, and `--apply` only adds the first bucket.
Exclusions and their reasons go to `seed_exclusions.txt`, so the same records
are not re-proposed on every run.

There is an agent for this at `.claude/agents/seed-refresh.md` — run it weekly
or monthly. It is deliberately not urgent: citing authors take months to find
and cite new work.

## Graph visualisation

```bash
python3 export_graph.py      # citations.db -> graph.json
python3 serve.py             # then open http://localhost:8777/graph.html
```

Force-directed graph of the whole store. Nodes are works (blue = Arcadia or
Radial, orange = external citing work, radius scales with how often the work is
cited within the graph); edges are citations, coloured by kind.

The two checkboxes toggle **intra-corpus** and **external** edges
independently. Hiding a kind also hides any node left with no visible edge —
the node set is derived from the surviving edges on every change rather than
filtered separately, so an orphan cannot linger.

| View | Nodes | Edges |
| --- | --- | --- |
| both | 114 | 101 |
| external only | 73 | 54 |
| intra-corpus only | 49 | 47 |

(Nodes are works, not DOIs — `export_graph.py` applies the same version
clustering the widget does, so the five eLife DOIs of one paper are one node.)

That contrast is the point of the toggle: the corpus's internal citation
network and its external reach are almost disjoint structures.

**Which source sees the internal one depends on the publisher**, and the split
is absolute:

| citing side | source that sees it | edges |
| --- | --- | --- |
| Arcadia | `google-scholar` only | 45 |
| Radial | `openalex` only | 5 |

Radial deposits reference lists to DataCite, so its outgoing citations are
visible to any index that reads them. Arcadia does not, so nothing but full-text
search finds Arcadia citing Arcadia. An API source reporting an Arcadia
intra-corpus edge would therefore mean Arcadia had started depositing
references — worth checking rather than assuming.

Hover highlights a node's edges and dims the rest; nodes can be dragged; the
layout is a small force simulation written inline — no library, no CDN, so the
page works offline.

Re-run `export_graph.py` after any harvest to refresh `graph.json`.

## Agents

Three agents live in `.claude/agents/`, matching the three ways this store gets
new data:

| Agent | Covers | Cadence |
| --- | --- | --- |
| `seed-refresh` | new Arcadia/Radial DOIs from DataCite | weekly–monthly |
| `citation-poller` | the five API sources | monthly, or after seeding |
| `scholar-importer` | Google Scholar via Publish or Perish (manual) | as exports appear |

The natural order is **seed-refresh → citation-poller → scholar-importer**: a
DOI absent from `seed_dois.txt` is never searched by anything.

```bash
python3 harvest_report.py        # source health + staleness
python3 scholar_status.py        # Scholar pipeline state
python3 check_seed.py            # seed list vs DataCite
```

Each agent's judgment call is different, and that is why they are separate:
`seed-refresh` decides whether a new DOI is a real publication; `scholar-importer`
decides whether an unmatched title is an artifact or a missing work;
`citation-poller` decides whether a zero means "nothing new" or "this source
broke".

## Count-only sources

`source_count` holds citation **counts** from sources that report a number
without naming the works behind it. One source so far:

| Source | Method | Works | Total |
| --- | --- | --- | --- |
| `google-scholar` | Publish or Perish export | 120 | 276 |

```bash
python3 import_scholar.py [path/to/PoP_results.csv]
```

**Why not `edge`.** Every other source yields "work A cites work B". A Publish
or Perish export yields one row per *cited* work with a `Cites` total: the DOI
column is empty on all 125 rows, and the only pointer to the citing works is a
`CitesURL` Scholar page that blocks automated access. There is nothing to put
in `citing_doi`. Writing rows anyway would fabricate observations, and dropping
the file would discard the largest coverage signal in the comparison — hence a
separate table.

**Counts here are not comparable to `COUNT(*)` on `edge`.** An edge is an
observed citing work; a count is a source's assertion that some exist. Scholar
reports 276 citations across 120 works where the edge store holds 58 across 20,
and **59 works Scholar considers cited have no edge at all**. That gap is the
interesting number: it is the headroom the enumerable sources have not reached.

**Matching.** PoP emits no DOI, so rows are tied to our DOIs by thestacks.org
URL slug (119 rows) with normalised title as fallback (1). Five rows matched
neither — unrelated "The Stacks" items (a red tree vole survey, a coyote case
study, a 1999 jazz piece) correctly excluded.

### Data Citation Corpus on BigQuery

```
ds-open-datasets.make_data_count.data_citations_latest
```

8.7M rows / ~700 MB, refreshed monthly from `ds-make-data-count.public`, CC0,
US region. Needs `gcloud auth login` and `BQ_BILLING_PROJECT` in `.env` —
queries are billed to **yours**, not to the public project that hosts the data.
Our prefix filter scans **474 MB per query**, so BigQuery's 1 TB/month free
tier covers roughly 2,100 runs; the poller asks for it every 14–90 days.

The project id is passed to every `bq` call explicitly rather than left to
`gcloud config set project`. Ambient gcloud state is invisible at the call
site, shared with every other tool on the machine, and a wrong value bills a
project you did not intend while nothing in the repo looks any different.

```bash
python3 sources_bigquery.py --discover   # find the table, print its schema
python3 sources_bigquery.py --dry-run    # bytes this query will scan
python3 harvest.py data-citation-corpus
```

**Column names are not what you would guess**, and an earlier draft of the
adapter guessed wrong:

| expected | actual |
| --- | --- |
| `doi` | `publication_doi` |
| `type` | `citation_type` |

A wrong column name fails as an opaque `bq` error rather than anything
diagnostic, which is why `--discover` now prints the schema and warns when the
columns the adapter needs are absent.

The classification survives into `edge_source.source_ref` as
`release:citation_type` — currently **21 Secondary, 12 Unclassified, 0
Primary**, which fits what `FINDINGS.md` says about reuse being the signal that
matters here.

**The live query returned exactly the 33 edges the previous one-off TSV had**, the 
migration to live BQ query is verified to change nothing except where the data comes from.

The `tsv` adapter is still in `harvest.py` (`python3 harvest.py tsv file.tsv`)
but is no longer part of the flow — keep it for replaying an archived extract
or for working offline, not for routine harvesting.

## Versions — one work, several DOIs

A single work routinely has more than one DOI, on both sides of an edge, and
counting DOIs instead of works gets the answer wrong in opposite directions.

**Cited side — aggregate.** Radial mints a concept DOI plus one per version
(`jkxj-tw08` ⇄ `ettm-xg90`, `nptr-qp17`). A citation to any version belongs to
the work, so their edges are unioned. Arcadia does not do this: all 126 Arcadia
DOIs are standalone.

**Citing side — deduplicate.** The same paper arrives as a bioRxiv preprint,
as the journal article, and (for eLife) as `.1/.2/.3` reviewed preprints. Each
is a genuine separate assertion by a source, but it is one citing work and must
count once. Before clustering, `arcadia-znum-bm22` showed **5** citing
publications where the honest answer is **1** — five DOIs, one eLife paper.

`cluster.py` builds `work_cluster` from four signals, strongest first:

| signal | confidence | catches |
|---|---|---|
| `datacite-relation` | authoritative | Radial concept ⇄ version (`IsVersionOf`/`HasVersion`) |
| `openalex-work` | high | preprint ⇄ journal — same OpenAlex work id |
| `title+stem` | heuristic | eLife `.1/.2/.3`, which OpenAlex does **not** cluster |
| `title+author` | heuristic | preprint/journal pairs OpenAlex has not linked |

No single signal is sufficient. OpenAlex merges `10.1101/2025.10.21.683652`
with `10.7554/elife.109644.3` (one work, `W4415441642`) but gives
`elife.109644`, `.1` and `.2` three separate ids. Conversely, citing-side
version relations are often simply unknowable — a bioRxiv DOI carries no
pointer to the journal version — so the heuristics are accepted as best
guesses by design.

**`edge` is never collapsed.** It records what sources actually said, and five
eLife DOIs really were five assertions; merging them there would destroy
provenance and make re-harvesting non-idempotent. Clustering is applied on the
way out, in `export.py` and `export_graph.py`.

**What the widget shows** is the most recent version in the cluster, preferring
the version of record on a date tie and the version-agnostic DOI over a pinned
one (`10.7554/elife.109644`, not `.3`). The DOIs it subsumes travel in
`also_as`, and `sources` is the union across all of them, so a collapse is
auditable rather than silent.

**The widget needs no version logic.** `export.py` writes the work's file under
*every* member DOI, so a reader landing on `ettm-xg90` gets the same payload as
one landing on `jkxj-tw08` — previously that page 404'd and the widget rendered
nothing. This matters because the widget is the hardest piece to change once it
is embedded in The Stacks.

```
python3 cluster.py            # rebuild clusters (network: DataCite + OpenAlex)
python3 cluster.py --no-openalex
python3 export.py             # work files + version aliases
```

## The poller — adaptive scheduling

`poller.py` is the bot. It runs from cron as **plain Python and invokes no
model**, so a week in which nothing is due costs nothing; Claude is involved
only when you poke it.

```
python3 poller.py --status    # what is due and why (no network)
python3 poller.py             # honour the schedule — the cron entry point
python3 poller.py --poke      # everything now, ignore the schedule
python3 poller.py --dry-run   # decide and print, touch nothing
```

### The run, end to end

```mermaid
flowchart TD
    CRON["cron · daily 08:00<br/><i>run_poller.sh</i>"] --> POLLER{{"poller.py<br/><b>plain Python — no model</b>"}}
    POKE["poke<br/><i>poller.py --poke</i>"] -.->|skip schedule| POLL

    POLLER --> SEEDQ{"seed check due?<br/><i>7–30d</i>"}
    SEEDQ -- no --> DUE
    SEEDQ -- yes --> SEED["<b>check_seed.py</b><br/>ask DataCite for new<br/>10.57844 / 10.82153 DOIs"]
    SEED --> NEWDOI{"new DOIs?"}
    NEWDOI -- no --> DUE
    NEWDOI -- yes --> RESET["reset all sources<br/>to min interval"] --> DUE

    DUE{"any source due?"} -- no --> EXIT(["<b>exit silently</b><br/>no Slack · no tokens"])
    DUE -- yes --> POLL

    subgraph POLL ["poll only what is due"]
        direction LR
        OA["openalex<br/>3–28d"]
        OC["opencitations<br/>3–28d"]
        EP["europepmc<br/>3–28d"]
        DE["datacite-events<br/>7–56d"]
        DC["corpus<br/>14–90d"]
    end

    POLL --> ADAPT["<b>reschedule each source</b><br/>found new × 0.6 → min<br/>found none × 1.6 → max"]
    ADAPT --> CHANGED{"store changed?"}
    CHANGED -- no --> REPORT
    CHANGED -- yes --> PUB

    subgraph PUB ["publish"]
        direction LR
        ENR["enrich.py"] --> CL["cluster.py"] --> EX["export.py"] --> GR["export_graph.py"]
    end

    PUB --> REPORT["notify.py"]
    REPORT --> SLACK(["<b>Slack DM</b><br/><i>source · last run · seen · new</i>"])

    classDef act fill:#e8f5ee,stroke:#4a8,color:#132
    classDef out fill:#fdf2e3,stroke:#d9a441,color:#3a2a08
    classDef quiet fill:#eef2f7,stroke:#88aabb,color:#223344
    class SEED,RESET,ADAPT,ENR,CL,EX,GR,REPORT act
    class SLACK,POKE out
    class EXIT quiet
    style POLL fill:#fbfcfd,stroke:#b9c6d4
    style PUB fill:#fbfcfd,stroke:#b9c6d4
```

**The two branches that matter.** `any source due? → no` is the common case
and it costs nothing: no Slack message, no model, a process that exits in about
a second. And `store changed? → no` skips the whole publish stage, because
re-exporting identical JSON only churns files the widget already has.

**Seed first, always.** Every run starts with `check_seed.py --apply`. Any
harvester only looks for citations to DOIs in `seed_dois.txt`, so a publication
missing from it is invisible rather than erroneous — no error, just a number
quietly too low. Polling before seeding would search the old list and find, by
construction, nothing for the new work.

**Each source carries its own interval**, which moves with observed yield:

| | start | bounds | why |
|---|---|---|---|
| `openalex` / `opencitations` / `europepmc` | 7d | 3–28d | the productive ones |
| `datacite-events` | 14d | 7–56d | has never contributed a stored claim |
| `data-citation-corpus` | 30d | 14–90d | updates in monthly batches |
| seed check | 7d | 7–30d | new publications appear slowly |

```
found new edges  ->  interval *= 0.6   (toward min_days)
found nothing    ->  interval *= 1.6   (toward max_days)
```

Bounded at both ends deliberately. Without `max_days` a quiet source drifts
toward never, and "quiet for six months" is not "will never report again" —
citing authors take months to find a paper. Without `min_days` a productive
source gets polled daily for marginal gain.

**New seed DOIs reset every source to its minimum.** Fresh material to search
is the one event that makes a previously-quiet source worth asking again, and
yield history gathered before those DOIs existed does not describe them.

Measured against a fixed weekly timer, over a year of silence: 71% fewer polls
for `openalex`, 65% for `datacite-events`, 51% for `data-citation-corpus`.

**Slack is only told when a source actually ran.** A run where nothing was due
exits silently — no post, no tokens.

## Slack summaries

Every `harvest.py` invocation posts one summary — source, last run, seen, new —
to Slack. One message per invocation, not per source, so a full harvest does
not fan out into five notifications.

Reached through an **Incoming Webhook** rather than a bot token: the webhook is
bound at creation to the single channel you choose, so it needs no OAuth
scopes, no app install and no token refresh, and the worst case for a leaked
URL is noise in that one channel.

Setup — create the webhook in the `asterainstitute` workspace at
<https://api.slack.com/apps> → *Create New App* → *Incoming Webhooks* →
*Add New Webhook to Workspace*. The install step asks which conversation to
post to; pick your own DM for private summaries, or a private channel with
only you in it if DMs are not offered there. Then:

```
cp .env.example .env     # .env is gitignored
# paste the URL into SLACK_WEBHOOK_URL
python3 notify.py        # preview the message
python3 notify.py --send # post it once, to check the channel
```

With no webhook configured the summary is printed instead of sent and the
harvest is otherwise unaffected — notification plumbing never fails a harvest
that already succeeded. `SLACK_ENABLED=0` mutes without removing the URL, and
`python3 harvest.py --no-slack` skips it for one run. The poster refuses any
URL not on `hooks.slack.com`.

## Tier 2 — enrich

Crossref first, DataCite as fallback. Failures are recorded (`lookup_failed`)
so a dead DOI is not re-queried every run.

Crossref titles carry inline markup (`<i>k</i>-mer`, `<sub>2</sub>`). These are
stripped at enrichment time: the widget escapes everything it renders — it has
to, or a title becomes an injection vector — so markup left in the data shows
up literally on the page.

## Tier 3 — widget

Static JSON, one file per cited DOI, filename `10.57844_arcadia-xxx.json`.
Static files rather than an API: The Stacks pages are served statically, so a
JSON file on the same origin needs no server, no runtime database, and adds no
availability risk beyond the CDN already serving the page.

```html
<div id="citing-publications"></div>
<script src="/js/citing-publications.js" data-base="/data/citations"></script>
```

The DOI is read from `data-doi`, else the script tag, else the page's own
`citation_doi` / `DC.identifier` meta or JSON-LD — so a page that already
declares its DOI needs no configuration.

Behaviour worth knowing:

- **Zero citations renders nothing.** An empty "Show citing publications"
  control reads as a failure; silence is better. A missing JSON file is treated
  the same way, so export only needs to write files for works that have
  citations.
- Uses native `<details>`/`<summary>` — the disclosure works without JS, is
  keyboard accessible, and is findable by in-page search when open.
- Emits a `citing-publications:open` event for analytics.
- Theme-aware via `prefers-color-scheme`; every colour is a `--cp-*` token.

### Source badges and filtering (advanced mode)

Every citation in the payload carries a `sources` array, so the widget can show
*which* index reported each one and filter on it — without re-fetching, since
the data is already client-side.

A single registry in `citing-publications.js` defines each source's short label,
full name and hue:

| id | badge | colour |
| --- | --- | --- |
| `data-citation-corpus` | `mdc` | violet |
| `openalex` | `oa` | blue |
| `opencitations` | `oc` | green |
| `europepmc` | `epmc` | orange |
| `datacite-events` | `dc` | pink |
| `crossref` | `cr` | yellow |
| `google-scholar` | `gs` | lime |

That one definition drives the badges, the demo's filter chips and the footer
credit line, so **adding a source means editing the registry and nothing else**.
(The footer previously kept its own hardcoded name map, which is why two
sources rendered as raw ids until it was pointed at the registry.)

Badges are hidden unless the host adds `cp-advanced` to the mount element:

```js
mount.classList.add("cp-advanced");               // show badges
CitingPublications.filter(mount, ["openalex"]);   // show only OpenAlex
CitingPublications.filter(mount, null);           // clear the filter
```

`filter()` hides list items and updates the count chip to match the visible set
— a chip reading 8 above a list of 3 is worse than no chip. With everything
filtered out it shows a short "No citations from the selected sources" line
rather than an empty list.

Colours differ in lightness as well as hue, so the badges stay distinguishable
in greyscale and for the common forms of colour blindness; each badge also
carries its full source name as a `title`.

### SPA mounting

The Stacks is a Vite build, so a client-side route change swaps the article
without firing `DOMContentLoaded` again. Auto-init alone would therefore render
once and never update. The widget exposes an API for that case:

```js
window.CitingPublications.mount(el, doi, baseUrl);  // render into el
window.CitingPublications.init();                   // re-run auto-discovery
```

`mount()` clears the target first, so a re-mount replaces the previous render
rather than appending a second disclosure.

### Demo

`widget/demo.html` runs against the real exported data, styled with The Stacks'
own typefaces (DM Sans / Newsreader / DM Mono) and colour tokens read from the
live site rather than approximated. A picker at the top switches between all
cited works, plus one with zero citations so the empty case is reachable. The
**Advanced** checkbox reveals per-source filter chips (each showing how many of
*this* publication's citations that source reported) and turns on the badges.

```bash
python3 serve.py            # then open http://localhost:8777/widget/demo.html
```

**Use `serve.py`, not `python3 -m http.server`.** The stdlib server sends no
`Cache-Control`, so browsers apply heuristic caching and keep serving a stale
`demo.html` or widget JS after an edit. The failure is quiet rather than loud:
an unrecognised source id falls back to `id.slice(0,4)`, so a stale widget
renders `google-scholar` as a grey `goog` badge while the filter chips — built
from the same registry — look right, which reads as an inconsistency bug that
is not in the code. `serve.py` is the same server with `no-store` set.

## Files

| | |
| --- | --- |
| `schema.sql` | `edge`, `edge_source`, `work`, `harvest_run`, `source_count`, `work_cluster` |
| `citations.py` | DOI normalisation + store access |
| `harvest.py` | Tier 1, source adapters |
| `enrich.py` | Tier 2, Crossref + DataCite |
| `cluster.py` | Version clustering → `work_cluster` |
| `config.py` | Reads `.env` — the only place that does |
| `notify.py` | Slack harvest summaries (Incoming Webhook) |
| `poller.py` | The bot: adaptive scheduling, seed-first, no model |
| `run_poller.sh` | Cron wrapper (logging, PATH, rotation) |
| `export.py` | Tier 3a, static JSON (work-level, + version aliases) |
| `widget/` | Tier 3b, JS + CSS + demo |
| `seed_dois.txt` | DOIs to track (140) |
| `FINDINGS.md` | Source comparison: Corpus vs OpenCitations |

## Not done yet

- ~~**Data Citation Corpus adapter.**~~ **Done** (2026-10-16) — queries
  `ds-open-datasets.make_data_count.data_citations_latest` directly; the TSV
  route is no longer needed.
- **Scheduling.** `poller.py` is written and tested, but **no cron entry is
  installed** — it only runs when invoked by hand. See *The poller* for the
  line to add, and note that cron on macOS needs Full Disk Access granted to
  `/usr/sbin/cron` or it fails silently.
- **Slack poke.** The webhook is outbound only. Triggering a run *from* Slack
  needs a slash command or Events subscription, which needs an app with a bot
  token rather than a webhook.
- **Primary/secondary.** Now captured, but only in `edge_source.source_ref` as
  `release:citation_type` (currently 21 Secondary, 12 Unclassified, 0 Primary).
  That is enough to query but not to filter on cheaply — a real column would be
  better if the widget ever surfaces reuse-vs-generation.
