# Small myositis TA atlas and reference benchmark

<a id="purpose"></a>
## Purpose and scientific boundary

This case study exercises native ThematicAtlases metadata discovery, MSC
conversion, grounded thematic review, and ontology harmonization for human
skeletal-muscle biopsies containing identifiable sporadic inclusion body myositis
(IBM) samples. Bulk RNA-seq, expression microarrays, single-cell RNA-seq and
single-nucleus RNA-seq are eligible. Mixed cohorts retain their comparators.
Blood-only, culture-only, animal-only, hereditary-myopathy, miRNA-only and
immune-repertoire-only experiments do not qualify.

The benchmark is a new reference baseline. Historical October myositis attempts
did not complete an atlas and are not a controlled performance comparison.
Reference assessments are agent-reviewed and source-cited, not expert gold
standards. Dataset accessions, independent cohorts, sample identifiers and donors
are different counting units.

The new pipeline decisions are unseen when the references are prepared and
sealed. Historical pilot behavior was known during setup, so this is not a fully
blinded assessment of historical system behavior. Agreement measures performance
on the discovered candidates; the search does not establish disease-wide recall.

<a id="workflow"></a>
## Workflow and interfaces

The focused runner is
`python -m benchmark_ThematicAtlases.benchmark_myositis COMMAND --root ROOT`.
Commands are `prepare`, `discovery`, `metadata`, `complete`, `report`, and
`reconstruct`.
`prepare` additionally requires `--source-cache` and `--model-config`; the model
configuration contains the existing pilot's `models.generation` and
`models.embedding` options. Copy a quiescent ontology snapshot independently into
`ROOT/ontostore` before preparation; hardlinks and nonempty source WALs are
rejected. Only the copy is rebased, its inherited external-response cache is
cleared, and its public ontology configuration is installed.

The runner composes `AtlasRuntimeFactory`, `QueryGenerator`, `ThematicReviewer`
and `AtlasHarmonizer`. `Atlas.create_atlas` generates at most one query and pauses
after `accession-graph`; `Atlas.resume` then pauses after `metadata`. Both gates
require 1–49 distinct supported review identities. Discovery may contain more
publications than datasets. Native repository alias handling remains authoritative;
the gate never truncates results or treats every identifier as an independent study.

Before `complete`, place `references.json` in the run root. It must identify
`reference_type` as `agent-reviewed, not expert gold standard` and contain one
assessment per candidate with `accession`, `label` (`relevant`, `not_relevant`,
`unsure`), `rationale`, and `evidence`. References are sealed before the first
pipeline review. The reviewer factory rechecks the size gate and sealed candidate
coverage after any metadata retried by native resume. The final phase resumes with
`review_filter="not_relevant"`,
grounded accession pruning, standard resource limits and one harmonization
worker. Uncertain and failed decisions remain visible. The validated final
`atlas.json` is a metadata atlas; expression matrices are not downloaded.

Grounding uses publication text and accession-keyed metadata summaries from the
existing `build_miniml_metadata_context` boundary. Its default cap is 2,000
characters per record, with the series title and selected sample-field values;
series summary and overall design are not included by default. Full canonical
metadata remains in the evidence bundle. The independent reference assessment
can consult that full metadata and primary sources, so reference and pipeline
assessments do not necessarily see identical evidence.

The ontology policy is deliberately cache-only: exact and semantic lookup,
target checking and model judging remain enabled; OLS fallback, ontology
downloads and missing lexical/semantic index builds are forbidden. This avoids
the uncached-ontology download that stopped an earlier pilot. Prepared ontology
indexes are warm; run checkpoints and model responses are fresh. The cached
public sources' dates remain part of the benchmark and are not described as the
latest ontology releases.

<a id="evidence"></a>
## Evidence and reproducibility

The run root contains the frozen configuration, source hashes, actual package
origins and Git identities for every invocation, ontology snapshot inventory,
queries, discovery/metadata evidence, reference seal, model-call evidence,
sanitized operational events, phase timings, SQLite checkpoints, final atlas,
and benchmark report. Python/package/source drift prevents continuation;
documentation-only or benchmark-only commits are recorded without invalidating
unchanged production source hashes.

The initial invocations recorded Python and the three editable package identities
and source hashes. The complete installed dependency inventory was added during
metadata collection, before thematic review; it is not described as a retroactive
pre-discovery snapshot. The harness now captures distribution versions and
dependency declarations on each live invocation and checks them on continuation.
No packages were installed or upgraded for this pilot.

`report` reads `CheckpointViews` and saved evidence without constructing model or
provider clients. It reproduces discovery, conversion/review/harmonization
checkpoint counts, reference agreement, unresolved/conflicting decisions,
reported model tokens and observed provider events. It does not rerun the live
search, metadata conversion or model inference. Failed model output is never
reclassified as a biological negative. Uncertain, missing and conflicting labels
are counted separately and together as unresolved; the report records its own
implementation's source hash. Stage wall/CPU measurements exclude
manual assessment pauses; process peak RSS is a high-water mark, not additive
across phases. The outer `complete` measurement overlaps its inner review and
harmonization measurements. Native resume can retry upstream stages, so phase
measurements are resume-to-pause elapsed time, rather than exclusive stage time.
Cache preparation is reported separately. Initial discovery HTTP attempts were
not instrumented; continuation HTTP counters and MSC conversion metrics have
separate coverage. OntoStore response-cache hits are instrumented; other internal
in-memory caches are not counted.
The phase clocks surround native resume calls; initial runtime checks, client
construction, pre-call inventory projection and post-call evidence serialization
are outside those clocks. Large checkpoint projections took additional minutes
in this run. Cache-readiness timing also excludes the initial filesystem copy
and preceding manual preflight work.

The report also exposes repository/provider coverage, retained sample identifiers,
mirrors, parent/subseries links, MSC preparation-cache hits, and per-accession
harmonization status with pending-review counts. A completed harmonization call
does not imply that every annotation is resolved. Matched, skipped, unmatched and
unscored targets are counted separately. The native publication status can require review
for unmatched annotations even when the separate pending-review queue is empty.
Ontology-match counts describe pipeline judgements. The independent reference
assessments evaluate dataset eligibility, not annotation correctness.
Target totals enumerate saved outcome lists. A failed harmonization can perform
lookup and model work before its error without publishing a partial target list;
that work remains in the timing logs and model-call evidence.
Conversions that never produced usable metadata retain their source identity,
failed execution and diagnostics from the saved `last_failure` outcome. When a
retry fails after usable output exists, that output and the latest failure remain
separate in the report.

The accession gate bounds thematic-review size, not collection cost. The live run
found an ALS parent with 2,906 sample records and six children. Standard MSC study
expansion revisited that family for separately discovered input accessions.
Evidence caching avoids repeated lookups within one conversion but does not
remove this cross-conversion work. The benchmark preserves these calls and their
timings; a future collection-efficiency comparison would need its own controlled
run and fidelity checks.

`reconstruct` uses `CheckpointViews.harmonization` and the public
`AtlasDocumentService.assemble` boundary to rebuild dataset and publication
contents from checkpoints. It reads only the saved run/atlas identity in
`completion-envelope.json`, and writes `reconstructed_atlas.json`. It does not
copy dataset contents from the published atlas.

From the parent workspace, reproduce the saved report and atlas without network:

```bash
.venv/bin/python -B -m benchmark_ThematicAtlases.benchmark_myositis report \
  --root .dev/myositis-baseline-20261117
.venv/bin/python -B -m benchmark_ThematicAtlases.benchmark_myositis reconstruct \
  --root .dev/myositis-baseline-20261117
```

A fresh live run uses a new directory and independently copied ontology snapshot,
then `prepare`, `discovery`, and `metadata` in that order. Inspect each saved
inventory and assess all candidates before `complete`. A newly generated query
or changed provider results may yield a different cohort; the frozen reference
labels apply only to this baseline. A 0/50+ gate failure requires an explicitly
revised query/run, never truncation of the original evidence.

<a id="validation"></a>
## Validation

Focused tests cover 0/1/49/50 candidates, duplicate and unsupported identifiers,
runtime mismatch, missing references, reference coverage, partial metadata,
pause/resume, failed/conflicting reviews and cache-only guards. Existing TA
recovery tests, AC candidate preparation and MSC ArrayExpress fallback tests
are run before live execution. Previous full-suite waivers remain waivers.

The focused benchmark/package checks passed 27 tests. An offline wheel build
from TA `027e9a0` verified that the runner and frozen reference JSON were included
byte-for-byte. It used the existing environment without installing dependencies
or enabling build isolation; `validation/wheel-packaging.json` records the
wheel and member hashes in the run directory.

<a id="reference-baseline"></a>
## Frozen reference baseline

The single generated query returned 20 publications and 22 supported accession
identities. MSC expansion added five identities, while repository alias handling
merged E-GEOD-3112 into GSE3112. The metadata pause therefore admitted 26 distinct
review targets, with no truncation. Five unsupported identifiers are retained
separately: DRA017123, EGAS50000000310, PHS000424.V8.P2, SRP133158 and
ZENODO:10841902. The unsupported EGA record accompanies a
[patient-biopsy single-nucleus and spatial-transcriptomics study](https://pmc.ncbi.nlm.nih.gov/articles/PMC11257986/).
Its absence is a concrete coverage gap; this baseline is not an exhaustive IBM
catalogue.

The [frozen agent-reviewed assessments](../src/benchmark_ThematicAtlases/benchmark_myositis/references_20261117.json)
contain seven positive and 19 negative labels, prepared before new pipeline review
decisions. The deduplicated mirror assessment is preserved separately. The
positive references have the following collected metadata:

| Accession | Eligible material | Sample rows | Metadata outcome |
| --- | --- | ---: | --- |
| E-MTAB-2141 | IBM, polymyositis and control biopsy exon arrays | 0 | Validation error |
| GSE102138 | IBM, Jo-1 myositis and control biopsy RNA-seq | 12 | Available |
| GSE128470 | Mixed inflammatory-myopathy biopsy expression arrays | 77 | Available |
| GSE151757 | IBM, tibial muscular dystrophy and control biopsy RNA-seq | 39 | Available |
| GSE151758 | Parent of eligible RNA-seq and miRNA studies | 70 | Available |
| GSE3112 | IBM, polymyositis and control biopsy expression arrays | 40 | Partial |
| GSE48280 | Laser-microdissected biopsy myofiber expression arrays | 19 | Available |

These are reference-positive candidates, not final pipeline retention results.
Their 257 rows contain 218 distinct repository sample identifiers; 39 identifiers
occur in both GSE151757 and GSE151758. The parent's 31 miRNA sample rows are included
in this metadata count, although the miRNA-only child is reference-negative.
Dataset eligibility does not perform assay-level sample pruning. None of these
counts estimates independent donors or cross-study cohort independence.

All 22 original collection inputs were attempted: 16 conversions were complete,
five partial and one failed. Projection and alias merging yield 16 available,
nine partial and one errored supported metadata records. E-MTAB-2141 failed
validation because protocol references P-AFFY-3 and P-AFFY-6 were not declared in
the package. Its publication still establishes reference eligibility. GSE3112's
merged record is partial because the ArrayExpress mirror retained ambiguous
linked-sample bindings; its direct GEO conversion completed successfully.

<a id="review-results"></a>
## Grounded review results

At the review pause, six of nine publication reviews had validated output. Three
contexts (PMIDs 41283441, 38600180 and 35383280) exhausted their two structured-output
attempts with `InvalidModelOutputError`. Returned model text is preserved but is
not scored as a validated decision.

| Accession-level outcome | Count |
| --- | ---: |
| Relevant | 3 |
| Not relevant | 1 |
| Unsure | 2 |
| No validated accession decision | 20 |
| Exact agreement with the frozen reference | 4 of 26 |

The three relevant calls were E-MTAB-2141, GSE102138 and GSE3112. GSE272898 was
excluded as a mouse experiment. GSE128470 remained unsure because its supplied
context did not explicitly establish biopsy collection; GSE48280 remained unsure
because the review could not explicitly exclude hereditary IBM. The independent
references consulted fuller repository descriptions and original-source evidence.
These two disagreements identify evidence and decision-boundary differences;
the agent-reviewed reference is not an expert adjudication.

With `review_filter="not_relevant"`, the native result retained 25 accessions:
all seven reference-positive targets and 18 reference-negative targets. This is
conservative retention of unresolved cases, not 25 positive IBM classifications.
There are 22 unresolved accession outcomes, including the two unsure decisions.
The retained metadata has 6,437 sample rows, 3,461 distinct sample identifiers and
2,976 identifiers shared across accessions. Neither harmonization nor a valid
document schema can resolve these thematic-review limitations automatically.

<a id="revision-transition"></a>
## Recorded runtime repair

The first metadata attempt completed nine conversion checkpoints, then received
an SRA HTTP 400 while enriching GSE102138. Its streamed response was not closed.
The next request waited indefinitely for the thread's sole pooled connection;
the preserved interruption traceback ends in urllib3's connection-pool queue.
The pilot was gracefully interrupted, preserving its checkpoints and diagnostics.

An offline regression reproduced the unreleased response after HTTP and body-size
failures. MSC commit `da75a1cfa5610882d961082f3e79c3482e768e0e` closes the response
in `finally`, including successful reads and parse-rejection paths. The focused
checks passed 38 tests plus 2 subtests, and related enrichment/XML/TA-resume checks
passed 70 tests plus 2 subtests. This changes response ownership, not metadata
schemas or conversion options.

The runtime mismatch gate rejected the changed MSC source hash before continuation.
The original configuration is preserved as
`configuration-before-msc-response-fix.json`; `runtime-revision-change.json`
records the explicit transition from MSC `bb391fa` to `da75a1c`. The same native
checkpoint database is resumed. MSC's changed source fingerprint invalidates the
earlier nine conversions for reuse, so native resume recollects them; their
earlier outputs remain in the preserved pre-repair metadata evidence and logs. Initial
metadata timing therefore includes the stalled interval and diagnosis; resumed
timing is reported separately. This is a repaired case-study baseline, not a
single-revision throughput comparison. The parent adapter's accepted pins are
unchanged; this local repair is recorded as a pilot runtime override.

The first resume exposed a second recovery defect: TA interpreted a stage position
of `metadata/running` as an already completed metadata pause, leaving 13 supported
targets pending. A regression for interrupted metadata and review stages failed
before the fix. The pause controller now requires `paused` or `complete` when the
requested boundary equals the current stage. Earlier completed boundaries remain
idempotent while later work is running. Recovery/harness checks passed 31 tests;
existing pause/fork and staged-worker checks passed 46 tests. The no-op resume's
inventory and timing are retained, and the second runtime transition is recorded
before continuing collection. The original generated query is reused.

Run evidence is local under the parent workspace's ignored
`.dev/myositis-baseline-20261117/`. Harmonization results and final validation will
be recorded here when execution completes; the reviewed baseline does not yet
claim a completed atlas.
