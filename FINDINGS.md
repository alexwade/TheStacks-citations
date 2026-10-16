# Data citation edges — curated list vs. automated sources

Source data: `citation_edges.tsv` — 33 edges, 14 Arcadia dataset DOIs
(`10.57844`), 33 distinct citing publications.

**Provenance.** These come from the **Make Data Count Data Citation Corpus**, a
CC0 resource built by Digital Science/Dimensions in collaboration with Make Data
Count and DataCite. It aggregates data-article links from several methods —
metadata workflows, manual curation, and machine learning over full text — and
is published on Google BigQuery via ORION-DBs, updated on a rolling basis. The
October 2026 release carries 8,751,192 citations from 2,081,909 articles to
4,508,541 distinct datasets.

That provenance matters for reading the comparison below: this is not a hand-
curated sample, and it is not a general citation index. It is purpose-built to
find *data* citations.

Compared against the seven-source sweep in `../openalex/`, where DataCite is
treated as ground truth for metadata and OpenCitations was the strongest
citation source (19 enumerated, all external).

## Headline

| | Edges |
| --- | --- |
| Curated list | **33** |
| Found by OpenCitations | 13 |
| **Curated, missing from OpenCitations** | **20 (61%)** |
| OpenCitations has, curated list lacks | 6 |

Neither list contains the other. Union is 39 edges; the intersection is 13.

## Coverage by dataset

Eight of the 14 datasets have **no** OpenCitations coverage at all:
`znum-bm22`, `743p-ty94`, `xdmk-yq0w`, `tuvv-w59k`, `fh8f-xz51`, `cc5j-a519`,
`5953-995f`, and `z08x-v798` (which has one OC edge, but not one on this list).

## Why the gap exists

The 61% miss rate is not a defect in OpenCitations — it is a difference in what
is being indexed.

General citation indexes are built from **reference lists**. Data citations
frequently do not appear there: they appear in Data Availability Statements,
in methods sections, as accession numbers in running text, or in supplementary
material. A dataset DOI mentioned in "Data are available at
https://doi.org/10.57844/…" is invisible to an index that parses references, and
that is exactly the shape of a data citation.

The Data Citation Corpus exists because of this gap, and mines full text
specifically to close it. So the right reading of the table above is not
"OpenCitations is 61% incomplete" but "61% of these data citations live
somewhere a reference-list index does not look."

This reframes the earlier finding in `../openalex/SOURCES.md` that no source
carried reference data for the Arcadia corpus. Reference lists were never going
to be where dataset reuse shows up.

## What the automated sources miss

The 20 missing edges skew toward **publisher DOIs**, not preprints:

| Prefix | Missing | Publisher |
| --- | --- | --- |
| 10.1016 | 4 | Elsevier |
| 10.64898 | 3 | (bioRxiv's newer prefix) |
| 10.1093 | 3 | Oxford University Press |
| 10.1101 | 2 | bioRxiv/medRxiv |
| 10.1371 | 2 | PLOS |
| others | 6 | eLife, Frontiers, Nature, IEEE, Research Square, arXiv, Wiley |

This is the inverse of what the earlier metadata comparison found. There,
OpenAlex *gained* coverage by resolving preprints to their published versions.
Here the automated indexes are missing **published, versioned-of-record
citations** of datasets — exactly the citations that matter most for
demonstrating data reuse.

## Identifier normalisation matters

A naive set comparison reported 7 OpenCitations edges absent from the curated
list. One was `2511.21476` against the curated `10.48550/arxiv.2511.21476` —
the same work under two identifier forms, because OpenCitations returns an id
bundle and some citing works carry no DOI.

Normalising arXiv DOI ↔ bare arXiv id removes that false disagreement. Any
comparison of citation edges across sources needs this step, or it will report
differences that are purely notational.

## Primary vs. secondary — the distinction that matters here

The Corpus classifies each citation (~92% of the October 2026 release):

- **Primary** — the citing paper *is* a data paper: it describes or announces
  the dataset.
- **Secondary** — the citing paper is ordinary research that mentions or cites
  the dataset in the course of doing something else.

For demonstrating **data reuse**, secondary is the measure. A primary citation
is the dataset's own descriptive paper pointing at it — necessary for the record,
but it is not evidence that anyone else picked the data up. Counting the two
together inflates a reuse metric with what is effectively self-description.

**This extract has no classification column** — just `dataset_id` and
`publication_doi` — so the split cannot be computed from it. A weak proxy is
available, though: all 33 citing publications carry external prefixes (eLife,
bioRxiv, OUP, Elsevier, PLOS, Nature, Frontiers, IEEE, Wiley), and **none is an
Arcadia `10.57844` or Radial `10.82153` DOI**. Arcadia's own descriptive pubs
are therefore not in this list, which is consistent with these being
predominantly secondary citations — genuine third-party reuse.

That is a proxy, not the label. A data paper describing an Arcadia dataset could
perfectly well be published in eLife and carry an external prefix. The
classification field is the only way to know, and it is worth pulling.

## Next step: query the full corpus

These 33 edges are a sample. The full corpus is queryable on BigQuery under CC0,
so the Arcadia and Radial prefixes can be pulled directly rather than supplied by
hand — **with the primary/secondary classification included** — and the same
query gives the citing side's funder and institution when joined against
Dimensions.

No `bq` or `gcloud` CLI is installed locally; that is the only prerequisite.

## Open questions

- The 6 OpenCitations-only edges: citations the Corpus has not picked up, or
  false positives in OpenCitations? `arcadia-a7cb-9f5c` does not appear in the
  Corpus sample at all.
- `10.64898` appears on both sides; confirm the registrant before relying on the
  publisher breakdown above.
- This extract carries no classification column (see below). Pulling it from
  BigQuery would let primary and secondary citations be separated.

## References

- [Data Citation Corpus documentation, release 3.0](https://makedatacount.org/data-citation-corpus-documentation-release-3-0/) — Make Data Count
- [Dimensions on BigQuery — open datasets](https://docs.dimensions.ai/bigquery/open-datasets.html)
- [ds-make-data-count-pipeline-external](https://github.com/digital-science/ds-make-data-count-pipeline-external) — the public pipeline release
