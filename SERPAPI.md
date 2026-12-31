# Speclet: SerpApi as a replacement for Publish or Perish

*Automating the Google Scholar step of the citation harvest*

Alex Wade · 30 December 2026 · Status: trial run; proposal, for discussion

## Purpose

Google Scholar is the only source that sees many of the citations to publications in The Stacks.
It holds 65 of our edges, and it is the only source for 45 of the Arcadia intra-corpus edges. It
is also the only source that I currently harvest "by hand". Today each refresh means running Publish or Perish
(PoP) on a desktop, exporting one CSV per cited work, and importing the CSVs with
`import_scholar.py` and `import_scholar_edges.py`. That is why Scholar is listed as out of scope
in the plan to run the poller as a scheduled GitHub Action.

I propose using SerpApi as a scripted replacement for the PoP step, so that Scholar can be
polled on a schedule like every other source.

## Recommendation

Add SerpApi to the poller as a new source, `google-scholar-serpapi`. Keep the PoP import path as
a fallback rather than deleting it. A first trial on 30 December (see Trial results) supports
this. Three reasons:

1. **It returns the same data PoP does, in a form a script can use.** SerpApi's Google Scholar
   API returns each work's citation count and a `cites_id`. Querying with `cites=<cites_id>` then
   returns the list of works that cite it, which is the same list as PoP's "Retrieve Citing
   Works". In the trial it found every citing work PoP had found for three works (32 of 32).
2. **It removes the step that breaks edges.** PoP merges the citing works if more than one cited
   work is selected, so today the cited work has to be carried in the CSV filename. A `cites`
   query is always for exactly one work, so each citing work arrives already tied to the work it
   cites.
3. **It is cheap at our volume.** A full sweep is about 100 searches (see Cost estimate), which
   fits the free plan if we poll only the works whose count has changed, and costs $25 a month
   if we do a full sweep each week.

The main risk is legal and platform risk (see Risks). Treating SerpApi as one replaceable input,
with PoP kept as a fallback, limits what we lose if the service goes away.

## What SerpApi is

SerpApi is a commercial service that runs searches on Google and other search engines and
returns the results as JSON. It deals with the proxies and CAPTCHAs that make Scholar refuse
scripted access. It offers several Scholar engines; the two this plan needs are:

| Engine | Parameter | What it returns |
|---|---|---|
| `google_scholar` | `q=source:"The Stacks"` or a title | Results with a `cited_by` block: total count and `cites_id` |
| `google_scholar` | `cites=<cites_id>` | The works citing that work, 20 per page |

**What it does not change.** SerpApi returns what Scholar shows, so citing works arrive without
a DOI field. The resolution in `import_scholar_edges.py` (Stacks titles, then DataCite, then
Crossref by title) is still needed; only its input changes from a PoP CSV to SerpApi JSON. (NB:
the result links often contain a DOI, which helps; see Trial results.)

## Trial results (30 December 2026)

The trial used `serpapi_scholar.py` on the free plan: 15 searches in all, and no failed
requests.

**Counts.** One `source:"The Stacks"` query, paged 20 at a time, matched 141 Stacks works with
331 citations between them (90 works with at least one). The October PoP export had 120 works and
276 citations. The extra works are publications from the last two months; the extra citations
are partly new and partly on those works.

**Citing works.** For three works already imported from PoP, SerpApi returned each citing work
PoP had found, and one more published after the PoP export:

| Work | PoP titles | SerpApi titles | In both | SerpApi only | Unresolved |
|---|---|---|---|---|---|
| `arcadia-1896-ke33` | 5 | 5 | 5 | 0 | 0 |
| `arcadia-33b4-4dc5` | 15 | 16 | 15 | 1 (new since October) | 2 |
| `arcadia-jfbp-7p11` | 12 | 12 | 12 | 0 | 0 |

At the DOI level the two routes agree on each edge in the database; the one difference was a bug
in the new script (below), since fixed. The two unresolved rows are Scholar parsing artifacts
("The approach", "Salpingoeca rosetta"), the same kind the PoP import reports.

**What we learned.**

1. **Matching by URL slug does most of the work.** 119 of the 141 works were matched by their
   thestacks.org URL slug. Another 21 are publications newer than the local DataCite snapshot,
   and were matched only after adding a live DataCite title lookup (now in the script). The 11
   still unmatched all have zero citations, so nothing is lost today; a later fix is to match
   against the titles of the DOIs in `seed_dois.txt`, which are always current.
2. **The `source:` query drifts.** After about 160 results, `source:"The Stacks"` returns
   anything with "stacks" in its venue (library journals, books). The script now stops paging
   once a whole page has no Stacks links; that brings the counts step from 12 searches to 9.
3. **Result links often carry a DOI.** For `arcadia-jfbp-7p11`, 5 of the 12 citing works
   resolved from a DOI in the result link, with no title matching needed. Publisher links can
   add a view name after the DOI (Frontiers: `.../10.3389/fbinf.2026.1891949/full`); the script
   now strips these, after the trial surfaced one as a false difference.
4. **Saving the `cites_id` during the counts step pays off.** With it, fetching citing works costs
   one search per 20 citing works and nothing else; the three works above took 3 searches.
5. **The rate limit is not a constraint.** The free plan allows 250 searches an hour (not the 50
   suggested by the pricing page), so a full sweep fits in one run.
6. **DataCite title lookups are slow**, at about 25 seconds each. They cost no searches, but a run
   that needs many of them takes minutes; caching the results would help.

**Full sweep (30 December, after the trial).** Citing works for the other 87 works with Scholar
citations took 88 searches. Scholar returned 280 citing works; 258 (92%) resolved to DOIs, and
152 edges were new to the store, found by no other source. 145 of the 152 are Stacks publications
citing other Stacks publications, which the reference-list sources (OpenAlex, OpenCitations)
barely see; the other 8 are external papers. Every Stacks-to-Stacks match was an exact title
match. The store went from 222 to 374 raw edges, and from 180 to 317 citing works (across 49 to
91 cited works) after version clustering.

## Plan

**Phase 1: trial (done, 30 December 2026).**

1. Store the key as `SERPAPI_KEY` in `.env`. It is in `SECRET_KEYS` in `config.py`, so that it
   is never logged.
2. Write `serpapi_scholar.py` with two steps:
   a) **Counts:** page through `source:"The Stacks"` and match each result to a seed DOI (by
   thestacks.org URL slug, then by title, as `import_scholar.py` does now). Write counts to
   `source_count` and keep each work's `cites_id`.
   b) **Citing works:** for each work with a count above zero, page through `cites=<cites_id>`
   and pass the results to the existing resolver. Write edges to `edge` with the source
   `google-scholar-serpapi`, so they sit alongside the PoP edges (`google-scholar`) rather than
   overwriting them, and show as their own `gs-api` badge in the widget.
3. Run it for three works we have already imported from PoP (for example `arcadia-1896-ke33`,
   `arcadia-33b4-4dc5`, and `arcadia-jfbp-7p11`) and compare the two sets of citing works.

   **Pass if** SerpApi finds at least the works PoP found (allowing for new citations since the
   PoP export), and the share of rows that resolve to a DOI is no worse. **Result: passed** (see
   Trial results).

**Phase 2: wire into the poller (done, 31 December 2026).**

4. `google-scholar-serpapi` is in the poller's source table with an interval of 6 days (6 at the
   shortest, 28 at the longest). It is 6 rather than 7 so that the weekly GitHub Action, whose
   start time varies by a few minutes, does not skip alternate weeks.
5. Each run refreshes the counts (about 8 searches), then fetches citing works only for works
   whose count went up since the count stored in `source_count`. The `cites_id` comes back with
   each count, so no separate table is needed. A work's new count is stored only after its citing
   works are fetched, so a run that stops early leaves the rest for the next run.
6. Each run is capped by `SERPAPI_MAX_SEARCHES` (default 60), so that a bug cannot use up the
   month's allowance. A quiet week costs about 8 searches, or about 35 a month.

**Phase 3: run in CI (done, 31 December 2026).**

7. `SERPAPI_KEY` is a GitHub Actions secret and the weekly Action passes it to the poller.
8. Keep `import_scholar_edges.py` for PoP CSVs, for spot checks and as the fallback.

## Cost estimate

From the trial: Scholar lists 141 Stacks works, 90 of them with at least one citation and 331
citations in all; the most cited has 27. Scholar returns at most 20 results per request, so
fetching all citing works takes 91 requests, and the counts step takes 9.

| Run | Searches | Notes |
|---|---|---|
| Full sweep | about 100 | Counts (9) plus all citing works (91); measured, not estimated |
| Incremental run | about 15 to 25 | Counts plus works whose count changed |

| Polling pattern | Searches a month | Plan | Cost a month |
|---|---|---|---|
| Incremental, weekly | about 100 | Free (250 a month) | $0 |
| Full sweep, weekly | about 400 | Starter (1,000 a month) | $25 |
| Full sweep, daily | about 2,700 | Developer (5,000 a month) | $75 |

(NB: the full sweep is measured from the trial; the monthly figures are estimates from it. They
grow with the seed list, which gained 39 DOIs in December alone. SerpApi does not bill overage on its standard plans;
using up the monthly allowance renews the plan early, at full price.)

For comparison, the PoP route costs nothing in fees but needs a person to run it; the last
per-work export was on 19 October.

## Risks

- **Legal and platform risk.** Google sued SerpApi in December 2025, alleging that it gets around
  Google's anti-scraping system in violation of the Digital Millennium Copyright Act (DMCA) and
  resells the results. SerpApi denies this and is contesting it; one report says the original
  complaint was dismissed and Google filed an amended one in December 2026. The suit names
  SerpApi, not its customers, but the service could lose access to Scholar or shut down. (NB:
  PoP also queries Scholar outside Scholar's terms; the difference is volume and that it runs on
  our own desktop.)
- **Public data.** The repository and `citations.db` are public. Edges from Scholar are already
  in the database, so this does not change what is published, only how it is gathered.
- **Scholar result limits.** Scholar returns at most 1,000 results for one query. That is far
  above our largest count today (27), so it does not affect us yet.
- **Matching quality.** Title matching is the weak link in both routes. In the trial, 2 of 33
  citing works were unresolved, both Scholar parsing artifacts rather than real papers.

## Open questions for discussion

1. Are we comfortable building a scheduled harvest on a service that is being sued by Google, if
   PoP stays available as the fallback?
2. Whose account and card should the key sit on? The trial used a personal free plan; a paid
   plan, if we need one, should probably be Astera's.
3. Is weekly incremental polling enough, or do we want a periodic full sweep to catch citing works
   that Scholar removes or merges?

## Sources

- [SerpApi Google Scholar API](https://serpapi.com/google-scholar-api)
- [SerpApi pricing](https://serpapi.com/pricing)
- [Google: Why we're taking legal action against SerpApi](https://blog.google/technology/safety-security/serpapi-lawsuit/)
- [Computerworld: SerpApi fights back against Google lawsuit](https://www.computerworld.com/article/4136288/serpapi-fights-back-against-google-lawsuit.html)
- [Search Engine Roundtable: Google's amended lawsuit against SerpApi](https://www.seroundtable.com/google-vs-serpapi-lawsuit-ammend-42756.html)
