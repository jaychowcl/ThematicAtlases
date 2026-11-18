# Small myositis TA atlas and reference benchmark

The original 2026-11-17 observations below remain frozen. Current implementation,
validation and the separate 2026-11-18 run are recorded in the
[reliability follow-up](#reliability-follow-up) and its
[43-item resolution checklist](#resolution-checklist).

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

The independent copy enables 17 public ontology frameworks; unconfigured files
in the inherited snapshot are inventoried but are not active lookup frameworks.
Initial read-only SQLite inspection created WAL/SHM sidecars beside the source
database. The final artifact-freezing step checks the source database's SHA-256
against its initial value; it does not claim the entire cache directory was
untouched byte-for-byte.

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

The existing workspace environment uses Python 3.12.3, TA 6.0.0, Agentic Curator
6.0.0 and MSC 9.0.0, with editable imports into their local source checkouts.
The generation model is `gemini-2.5-flash`; query embeddings use
`gemini-embedding-001` with 768 dimensions. The continued run's production source
baseline is TA `7833bd576bc3c3a49137089fb4e446d1274e80c2`, AC
`bf8f78f79d6547a7804054e42d828d73d3862276`, and MSC
`da75a1cfa5610882d961082f3e79c3482e768e0e`. Later TA commits add benchmark/reporting
code and documentation; per-invocation Git identities and production file hashes
record that distinction. The two necessary production repairs are described
[below](#revision-transition).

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

`reconstruct` uses `CheckpointViews.harmonization(datasets=...)` with the frozen
`02_reviewed_datasets.json` input and SQLite outcomes, then the public
`AtlasDocumentService.assemble` boundary. It also obtains publication details
from the default checkpoint projection, matching the native resumed publisher's
two input sources. It reads only the saved run/atlas identity in
`completion-envelope.json`, and writes `reconstructed_atlas.json`. It does not
copy dataset contents from the published atlas. The reviewed input snapshot is
required alongside the database; this is not reconstruction from SQLite alone.

The first offline audit exposed why that distinction matters. Default metadata
re-projection changed seven records' diagnostics; GSE137810 and GSE153960 also
had different metadata inputs, so their saved harmonization hashes did not match.
Both initial reconstructions agreed with each other but differed from the native
atlas. All 24 saved job hashes match the frozen live input. A regression failed
before the harness repair; the original failed audit is preserved under
`validation/reconstruction-initial/`. Production code and the published atlas
were not changed by this offline repair. The report separately records the
frozen live input's metadata statuses and sample identities. Its 25 retained
records contain 22 available, two partial and one errored metadata statuses;
the sample identities still match the published atlas. Harness commit `bca4e97`
records the repair and explicit native-versus-detailed target counts; 33 focused
harness and checkpoint-view tests passed.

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

The initial benchmark/package checks passed 27 tests. After the offline
reconstruction repair, 33 harness/checkpoint-view checks and three package checks
passed. Offline wheel builds from TA `027e9a0` and the final harness revision
`bca4e97` verified the runner and frozen reference JSON byte-for-byte. They used
the existing environment without installing dependencies or enabling build
isolation. `validation/wheel-packaging.json` preserves the initial result;
`validation/final-wheel/verification.json` records the final wheel/member hashes.

The live runner exited successfully after validating the published schema-1.1
`AtlasDocument`. Its native run status is `partial`: 25 datasets and eight
publications, with 17 harmonized datasets and eight failed datasets. The latter
combine seven harmonization failures and the one metadata failure; the native
harmonized count includes the 11 degraded results discussed below. Publication
does not remove the 22 unresolved thematic decisions.

The postflight source/package identity check matched the configured runtime, and
`pip check` reported no broken requirements.

The final offline audit passed with socket connection operations blocked.
Two isolated reconstructions were byte-identical and equal as JSON documents to
the native atlas. Native and reconstructed file hashes differ because their
writers use different Unicode escaping. Two independently built benchmark
reports were byte-identical. Reference-seal, accession/sample-count,
harmonization-count and disabled-OLS checks passed. SQLite integrity checks passed
for the original checkpoint database and its standalone backup.
`validation/final.json` records the assertions and exact artifact hashes.

The successful audit took 909.30 wall seconds and 2,256.34 CPU seconds, including
child processes; `/usr/bin/time` reported maximum RSS of 4,689.45 MiB, not combined
concurrent memory. Its measurements are in `validation/final-resources.txt` and
are separate from atlas execution. The initial failed audit remains separately
preserved. Ten affected documentation links/anchors and two routing checks passed.

All paths below are relative to the parent workspace's ignored
`.dev/myositis-baseline-20261117/` directory:

| Artifact | Purpose |
| --- | --- |
| `atlas.json` | Validated native partial atlas |
| `harmonization_details.json` | All detailed target records, statuses and errors |
| `benchmark_report.json` | Deterministic counts, reference scoring and resource observations |
| `references.json`, `reference_seal.json` | Frozen source-cited assessments and seal |
| `unsupported_accessions.json` | Unsupported-identifier inventory |
| `frozen-checkpoint.sqlite3` | Consistent standalone checkpoint backup |
| `reconstructed_atlas.json` | Document reconstructed without provider/model calls |
| `validation/final.json` | Final audit results and principal artifact hashes |
| `artifact_manifest.json` | File hashes for the retained evidence bundle and ontology copy |

Keep the complete run directory, including the reviewed input snapshot and
`runs/` checkpoints, to execute the offline commands above. The standalone
database backup does not replace those additional frozen inputs.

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

The review inventory contains 24 GEO and two ArrayExpress identities; the final
retained inventory contains 23 GEO and two ArrayExpress identities.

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

<a id="harmonization-results"></a>
## Harmonization outcomes

All 24 eligible metadata jobs reached a saved terminal outcome. Across the 25
retained accessions, six harmonizations succeeded, 11 were degraded but usable,
seven failed, and one was not run because usable metadata was absent. The seven
failures were GSE17503, GSE140261, GSE175861, GSE102138, GSE3112, E-MTAB-530 and
GSE48280. Their native error envelopes record `ValueError` without a message or
stack trace; this baseline does not assign an unverified root cause.

| Saved target outcome | Records |
| --- | ---: |
| Matched | 314 |
| Skipped | 89 |
| Unmatched | 135 |
| Unscored | 0 |
| Total | 538 |

These are target records across the 17 usable results, not distinct ontology
terms or independently verified correct annotations. Failed calls did work before
their errors but did not save partial target lists. All 17 usable results have
native publication status `review_required`; their saved queues contain 63
pending-review entries. Publication status also reflects unmatched annotations,
so an empty queue does not imply that annotation review is complete.

The native atlas's per-dataset `harmonization.targets` arrays are empty, despite
the 538 target records in `harmonization_details.json`. The native adapter expects
one of four path fields (`path`, `json_path`, `pre_hz_label_path`,
`pre_hz_field_path`); the saved AC targets use a different shape with occurrence
records. This publication projection gap remains a measured baseline outcome.
The report exposes native and detailed target counts separately; schema validity
does not establish that the detailed target list was transferred.

Among the seven reference-positive accessions, GSE151757 has a successful
harmonization, GSE151758 and GSE128470 have degraded results, GSE102138, GSE3112
and GSE48280 failed, and E-MTAB-2141 was not run. Parent/subseries overlap still
applies to these counts. This is an auditable construction benchmark with
unresolved curation outcomes.

The 2,906-sample ALS parent GSE137810 spent 1,476.56 seconds in its ontology
workflow, then approximately 6.5 further minutes elapsed before the next job
started. GSE153960 contained 1,838 sample records. These large retained negative
references demonstrate why an accession-count gate alone did not make this run
small in processing cost.

<a id="resource-use"></a>
## Observed resource use

| Measured phase | Wall seconds | CPU seconds | Process peak RSS MiB |
| --- | ---: | ---: | ---: |
| Cache setup | 205.51 | 103.82 | 39.11 |
| Discovery | 449.10 | 5.65 | 102.11 |
| Interrupted metadata attempt | 1,443.89 | 18.62 | 67.15 |
| No-op metadata resume before pause repair | 7.29 | 6.97 | 87.85 |
| Resumed metadata collection | 7,600.58 | 966.49 | 826.63 |
| Review resume to pause | 1,043.64 | 434.30 | 1,282.33 |
| Harmonization and native publication | 9,976.15 | 4,215.29 | 3,210.53 |

The outer `complete` measurement was 11,019.79 seconds wall and 4,649.59 seconds
CPU; it overlaps the review and harmonization rows and must not be added to them.
The 0.93-second cache-readiness measurement is nested within cache setup. Initial
copy/manual preparation, assessment pauses, and work outside each measured call
have the coverage limits described [above](#evidence). In particular, the runner's
post-call evidence projection and final validation are outside the measured
harmonization/publication call. Peak RSS values are process high-water snapshots,
not independent per-stage memory allocations.

Generation made 1,245 calls and 1,245 recorded transport attempts: one query,
one criteria derivation, 15 thematic-review calls, 39 ontology target-checking
calls, 814 candidate judgments and 375 field assignments. These totals include
structured-output retries. No generation transport retry was recorded. Every
generation call reported usage and model version `gemini-2.5-flash`.

| Reported generation usage | Tokens |
| --- | ---: |
| Prompt | 3,071,539 |
| Candidate output | 155,052 |
| Thoughts | 852,060 |
| Total | 4,078,651 |

The provider also reported 21,349 cached-content tokens; this is a subset of
prompt usage, not an additional token total. All 262 query-embedding calls
succeeded with one recorded transport attempt each. The embedding adapter does
not expose token usage, so that measurement remains null.

At Google's [standard online inference list prices](https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing)
checked on 2026-11-17, those generation tokens imply approximately **US$3.43**:
$0.916 input and $2.518 output including thoughts. The calculation uses $0.30 per
million ordinary input tokens, $0.03 per million cached input tokens, and $2.50
per million output tokens. `cost-estimate.json` preserves the inputs and formula
results. Embedding cost remains unmeasured because usage was unavailable. This
estimate excludes Codex usage, local computing, historical ontology-index
preparation, taxes and account-specific discounts; it is not a billing export.

The instrumented MSC request events cover the preserved collection attempts,
including work repeated after the source repair:

| Provider | Requests | Attempts | Retries |
| --- | ---: | ---: | ---: |
| GEO FTP | 58 | 58 | 0 |
| NCBI E-utilities | 12,322 | 12,322 | 0 |
| ENA Portal | 12,237 | 12,240 | 3 |
| BioStudies | 12 | 12 | 0 |

There were 11,681 MSC preparation-cache hit events. These counts are separate
from the inherited prepared ontology indexes and provider-reported cached prompt
tokens. The instrumented OntoStore external-response-cache boundary recorded
zero lookups and zero hits; this does not measure index reuse or other in-memory
caches. The report retains eight instrumented TA continuation HTTP calls;
initial discovery HTTP attempts were not instrumented. These are observed
request-event counts, not a claim of complete transport accounting for the
interrupted attempt.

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

The completed baseline and its evidence remain local. The native run's partial
status, unresolved eligibility decisions, failed harmonizations and publication
projection gap are preserved as benchmark findings. No remote publication was
performed.

<a id="reliability-follow-up"></a>
## Reliability follow-up: 2026-11-18

This follow-up writes native Atlas 1.2 while reading 1.0/1.1. It preserves the
original artifacts and references. The implementation contract is documented once
in [Atlas fidelity](codebase.md#atlas12-reliability),
[model diagnostics](codebase.md#model-diagnostic-attribution),
[AC generation/recovery](../../agentic_curator/docs/codebase.md#generation-allowances-recovery)
and [MSC pool ownership](../../meta_standards_converter/docs/codebase.md#bounded-pool-acquisition).
The new ignored evidence root is `.dev/myositis-reliability-20261118/` in the
parent workspace. It separates validation, repair replay, cache preparation and
live execution measurements. No remote publication is included.

The original workload contains **6,460 rows before review**, versus **6,437 after
review** excludes one 23-row dataset. The accepted ceiling is 6,437 **before**
review; therefore a repeat of that collection must pause. The native gate preserves
both inventories and exits with code 2 at a workload pause. The live follow-up
was stopped earlier by an external observer after checkpoint recovery already
established the excess; its existing signal handler exited 130 and the
interruption evidence is preserved separately below. It never truncates
records or uses reference labels to fit the limit. The 1–49 review-target gate
remains separate. Neither limit is a guaranteed monetary cap.

The central output allowance defaults to 65,536 for Gemini 2.5 Flash and the
separate thinking budget defaults to adaptive `-1`. Curator schemas and other
generation options are preserved. Bounded correction attempts raise a lower
allowance on truncation or request concise, complete JSON at the maximum.
Valid structured responses are accepted even if their finish reason is
`MAX_TOKENS`. Supported limits and dated price assumptions are linked in AC's
configuration documentation and recorded in each benchmark report.

The runner now enables series summary/design in the existing bounded context
builder, records omitted context, and retains missing-text and failed reviews.
Source observations, model-derived annotations, namespace-qualified sample IDs,
sample rows, overlaps and unknown donors remain separate. Full assessments are
transported without turning reasoning into quoted evidence. Source protocol gaps
remain gaps; no declarations are invented to make invalid records pass.

Commands add `replay --source-run ORIGINAL_ROOT`, which blocks network connections
and reproduces projection and JSON-parsing outcomes from frozen files. `report`
and `reconstruct` remain deterministic offline operations. Preparation validates
all installed distribution records, imports, dependency health, exact revisions,
dirty-file hashes, effective generation settings and independent cache contents.
Live invocations reject incompatible runtime identity. Cached ontology indexes
must already be compatible; OLS and rebuilding remain disabled.
This includes full-text search indexes: preflight reconciles their row counts
with source terms, and the cache-only store blocks AC's otherwise lazy FTS
builder. A missing or incomplete FTS index is an explicit preflight failure.

The original reference assessments are reused byte-for-byte; their hash and
candidate set are sealed with a separate provenance disclosure: the agent has seen the old pipeline decisions,
so this follow-up is not blinded. Newly discovered candidates require source-cited
assessments before their new review decisions. References remain agent-reviewed,
not expert gold standards; full-source reference assessment and bounded-context
pipeline assessment are different evidence conditions.

An exploratory replay was interrupted after locating excessive companion-key
scans in harmonized serialization. A regression failed at 61,000 key parses for
300 keys; grouping companions once removes those repeated scans. A frozen
fragment produced identical bytes with 3,801 versus 252 parses and 44 versus 9 ms
under profiling. This is not a full-pipeline speedup estimate. Broad checkpoint,
storage and persistent model-cache redesign remain deferred.

<a id="resolution-checklist"></a>
## Resolution checklist

“Implemented” describes tested behavior; it does not assert every provider or
model will succeed. Measurements and unresolved runtime outcomes are retained in
the evidence root. Historical validation waivers remain waived.

| # | Issue and resolution | Evidence or remaining limit |
| ---: | --- | --- |
| 1 | Implemented occurrence-shaped and flat harmonization projection. | [Fidelity regressions](../tests/test_atlas_reliability.py); source occurrence/native count reconciliation. |
| 2 | Implemented source lookup for absent raw values; unresolved pointers produce diagnostics. | Same regressions; no path strings substituted for raw values. [Evidence](../tests/test_atlas_reliability.py). |
| 3 | Implemented separate raw observations, annotations and derivation provenance. | [Summary implementation](../src/ThematicAtlases/publication/summary.py), native target provenance. |
| 4 | Implemented valid sample–platform associations; removed sole-platform inference. | Fidelity and summary contract tests. [Evidence](../tests/test_atlas_reliability.py). |
| 5 | Implemented connected verified-alias merging with deterministic whole-payload preference and conflict evidence. | Alias bridge/order regressions; parent/subseries remain relations. [Evidence](../tests/test_atlas_reliability.py). |
| 6 | Implemented accession repository identity separately from provider provenance, including verified ENA fallback. | Fidelity eligibility regression and existing provider-recovery tests. [Evidence](../tests/test_atlas_reliability.py). |
| 7 | Implemented independent metadata, review and harmonization status; historical absence stays unknown. | Atlas 1.0/1.1 reads and 1.2 round trips through TA/MSC. [Evidence](../tests/test_atlas_reliability.py). |
| 8 | Implemented full review details, nullable failed decisions and cleared failed confidence. | [Shared review validator](../../meta_standards_converter/src/meta_standards_converter/atlas_v1/review.py). |
| 9 | Implemented explicit retention of missing publication text and failed/uncertain review. | Review and fidelity regressions with `not_relevant` filtering. [Evidence](../tests/test_atlas_reliability.py). |
| 10 | Implemented package-list traversal, all-row counts, qualified IDs and overlap reports. | [Benchmark tests](../tests/test_myositis_benchmark.py); missing IDs remain explicit. |
| 11 | Preserved mixed cohorts and comparators; unsupported sample eligibility and donor counts remain unknown. | Source metadata equality and existing grounded exclusion contracts. [Evidence](../../agentic_curator/tests/test_grounded_review_evidence.py). |
| 12 | Implemented unresolved-items output with evidence pointers and intentional skips. | [Offline metrics](../src/benchmark_ThematicAtlases/benchmark_myositis/metrics.py), unresolved report tests. |
| 13 | Implemented retention of valid partial metadata separately from provider failures and completeness. | Metadata adapter, independent-status and MSC recovery regressions. [Evidence](../tests/test_atlas_reliability.py). |
| 14 | Preserved strict source validation; protocol declarations require authoritative evidence. | Original E-MTAB-2141 undeclared-protocol gap remains unresolved, not filled. [Evidence](#reference-baseline). |
| 15 | Enabled series summary/design and reported omitted bounded context. | [AC context tests](../../agentic_curator/tests/test_miniml_metadata_context.py). |
| 16 | Preserved existing bounded publication retrieval/fallbacks and report text coverage. | Publication-text checkpoints; no inferred full-text availability. [Evidence](../tests/test_myositis_benchmark.py). |
| 17 | Implemented one central 65,536 output allowance and removed curator ceilings. | [AC generation tests](../../agentic_curator/tests/test_generation_allowances.py). |
| 18 | Implemented independent adaptive thinking configuration and reported thinking usage. | Same tests; effective settings persisted per response. [Evidence](../../agentic_curator/tests/test_generation_allowances.py). |
| 19 | Implemented truncation correction inside existing attempt limits. | Lower-limit escalation, concise complete JSON at maximum, exhausted-attempt tests. [Evidence](../../agentic_curator/tests/test_generation_allowances.py). |
| 20 | Implemented separate transport, finish, parsing, semantic validation and acceptance evidence. | Structured-response tests accept valid `MAX_TOKENS` responses. [Evidence](../../agentic_curator/tests/test_generation_allowances.py). |
| 21 | Implemented sanitized diagnostic reasons, correlation/target IDs, attempts and response hashes. | AC diagnostic tests and TA review/system recovery checks; safe envelopes unchanged. [Evidence](../../agentic_curator/tests/test_generation_allowances.py). |
| 22 | Implemented compatibility identities and frozen-input replay; original unknown failure causes stay unknown. | Regressions reproduce confirmed classes; parse replay does not claim biological re-evaluation or recovery of missing historical diagnostics. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/replay.py). |
| 23 | Implemented cancellable, deadline-bounded pool acquisition without extra retry loops. | [MSC pool tests](../../meta_standards_converter/tests/test_http_connection_pooling.py), stream cleanup retained. |
| 24 | Preserved pacing/cooldowns and configured NCBI identity; report actual identity separately by caller. | MSC recovery checks and benchmark identity validation. [Evidence](../../meta_standards_converter/tests/test_provider_recovery.py). |
| 25 | Implemented 0/49/50 target and 6,437-row gates with preserved inventories. | Boundary, expansion, pause/resume and no-truncation tests; live recovery paused at 6,460 rows. [Tests](../tests/test_myositis_benchmark.py), [run](#reliability-live-run). |
| 26 | Retained existing request/preparation reuse; new provider deduplication deferred. | Existing cache-hit telemetry; no measured proof yet that broader reuse preserves identity and provenance. [Evidence](#reliability-validation). |
| 27 | Implemented exact-request repetition measurement; model memoization remains disabled. | Request hash includes prompt/options/effective model; per-target validation and side effects unchanged. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/metrics.py). |
| 28 | Ontology query optimization deferred after the initial lookup profile. | 51 frozen-label/framework lookups took 19.2 s under profiling; no query rewrite justified from this small sample. [Evidence](#reliability-validation). |
| 29 | Measured and repaired repeated companion scans; storage redesign deferred. | [MSC serialization profile](../../meta_standards_converter/docs/codebase.md#harmonized-serialization-cost), byte-identical frozen fragment and 51 regressions. |
| 30 | Implemented one canonical DEBUG log and concise INFO console. | Structured event/model evidence retained separately; no log evidence discarded. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/pilot.py). |
| 31 | Implemented cache-only preflight with independent content verification. | Missing/incompatible indexes fail; no OLS or automatic builds. [Evidence](../tests/test_myositis_benchmark.py). |
| 32 | Implemented interval-union active time and separate preparation/repair/wait/validation records. | Overlap regression; nested timings are not summed. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/metrics.py). |
| 33 | Implemented process-tree CPU and sampled simultaneous peak RSS. | Sampling interval and missed-child/shared-page limitations included in every measurement. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/measurement.py). |
| 34 | Implemented discovery HTTP attempts, provider attempts and logical correction counts separately. | Request traces and operation context correlate scopes; unreported counters stay unknown. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/metrics.py). |
| 35 | Implemented visible/thinking/embedding usage and dated list-price estimates. | Missing-usage tests; embedding billing-unit assumption is explicit, not an invoice claim. [Evidence](../tests/test_myositis_benchmark.py). |
| 36 | Report inherited indexes, run response cache, preparation hits and provider prompt-cache usage separately. | Cache scopes documented; uninstrumented caches are not reported as zero. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/pilot.py). |
| 37 | Refreshed conflicting editable metadata without upgrades; reject conflicting distribution entries. | All 137 observed distribution records consistent after refresh; originals preserved locally. [Evidence](../tests/test_myositis_benchmark.py). |
| 38 | Implemented runtime/package/config/cache freezing and mismatch rejection. | Source hashes, revisions, import origins, dirty files and invocation snapshots. [Evidence](../tests/test_myositis_benchmark.py). |
| 39 | Added fidelity/recovery regressions and updated consumer golden contracts. | TA/AC/MSC/GSK focused and package checks; historical full-suite waivers not relabeled. [Evidence](../../../docs/codebase.md#atlas12-reliability-acceptance). |
| 40 | Report agreement, coverage, failures and uncertainty separately with reference limitations. | Sealed reference provenance; missing/ambiguous pairs are unscored and the paused run has no agreement rate. [Tests](../tests/test_myositis_benchmark.py), [run](#reliability-live-run). |
| 41 | Reuse the saved query and compare discovered accessions with known eligible references. | Scope is the cited reference inventory, not exhaustive recall. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/references_20261117.json). |
| 42 | Replay frozen failures/expensive work and keep one harmonization worker. | One observational new baseline; broad concurrency experiments remain deferred. [Evidence](../src/benchmark_ThematicAtlases/benchmark_myositis/replay.py). |
| 43 | Preserve unsupported-accession inventory and explicitly unknown sample counts. | Native capability registry; no new repository adapters. [Evidence](../tests/test_myositis_benchmark.py). |

<a id="reliability-validation"></a>
## Follow-up validation and execution record

Before launch, focused checks passed for Atlas/MSC contracts (87), TA recovery and
reporting (131), AC's full suite (744 passed, 8 skipped), MSC provider/recovery
contracts (81), pool/stream ownership (26), and serialization fidelity (51).
Final benchmark, routing and packaging checks passed 80 tests; GSK's consumer
suite passed 561 tests with only its two source-pin gates held for acceptance.
Review contract 13 and its consumers passed a further 157 focused checks.
Earlier stale README and hard-coded source-pin assertions are recorded separately
from implementation failures. Final pins are accepted only after consumer tests.
Execution revisions and configuration were frozen before provider work. Later
summary/reporting repairs and documentation commits are recorded separately and
are not substituted for those execution revisions.


<a id="reliability-measurements"></a>
## Frozen-input repair and preparation measurements

The new execution uses Python 3.12.3 in the existing workspace `.venv`. All four
editable imports resolved to the recorded checkouts; 137 distribution records
were checked for conflicting dependency metadata, and `pip check` passed. The
execution revisions were clean:

| Repository | Package version | Execution revision |
| --- | --- | --- |
| TA | 6.0.0 | `8cfae222c73f1de316cf3c5de3c377ab1258b949` |
| AC | 6.0.0 | `e7b9085a8f762bd799b2527d1fb2f57baebcb429` |
| MSC | 9.0.0 | `83055d0c4fbb951498911666505129f82e4b81b7` |
| GSK | 6.0.0 | `299f9672c95e29706dbb599b8505e24ca8650f24` |

`configuration.json` records source-file hashes, distribution metadata, import
origins, model configuration and resource settings. Generation uses
`gemini-2.5-flash`, 65,536 output tokens, adaptive thinking `-1`, temperature zero
and the existing 120-second HTTP timeout. Embeddings use
`gemini-embedding-001`, 768 dimensions. Both retain the configured global location,
standard resource profile and one harmonization worker.

The independent ontology copy contains 17 public frameworks and 184 inherited
files, approximately 26.3 GiB. Content hashes were verified before rebasing the
copy. Its 39 inherited external-response rows were cleared; source caches were
preserved. Missing/incompatible vector or full-text indexes fail preflight, and
OLS, downloads and automatic index creation remain disabled.

The network-blocked replay projects **538 target groups to 63,856 native source
occurrences**, with zero unresolved projection occurrences and unchanged source
metadata. The repaired native Atlas 1.2 passed TA validation and the strict MSC
reader. Parsing the 1,245 saved model responses reproduced 1,127 parse successes
and 118 parse failures. This does not repeat semantic/biological review or
reconstruct diagnostics that the original run did not save. Eighty exact repeated
request groups were observed; model memoization remains disabled.

| Scope | Wall seconds | Process-tree CPU seconds | Sampled peak RSS MiB |
| --- | ---: | ---: | ---: |
| Independent cache copy | 54.0 | 21.7 | 26.5 |
| Cache setup and content checks | 279.0 | 166.2 | 77.4 |
| Interrupted exploratory repair replay | 918.7 | 912.6 | 1,484.2 |
| Completed profiled repair replay | 1,738.7 | 1,730.9 | 2,441.7 |
| Nested native input validation | 212.3 | 211.5 | 921.0 |
| Nested legacy projection | 113.2 | 112.4 | 1,312.1 |
| Nested native assembly | 873.5 | 868.5 | 1,725.0 |
| Nested native serialization | 535.9 | 534.9 | 2,444.9 |
| Frozen lexical ontology lookup profile | 19.2 | 18.0 | 639.9 |
| Checkpoint write/read/rewrite profile | 1.1 | 1.0 | 271.7 |
| Strict MSC read of repaired native atlas | 6.9 | 6.8 | 668.2 |

Nested rows overlap their enclosing replay and must not be added. Independent
250 ms samplers can observe slightly different peaks; memory peaks are never
summed. Profiling overhead is substantial, so these repair measurements are not
production-throughput estimates. The ontology profile covers 51 lexical lookups
(three frozen labels across 17 frameworks), excludes embeddings and does not
justify a broad query rewrite. The checkpoint profile preserved exact payload
bytes; storage redesign remains deferred.

A final regression found that blank sample/platform identifiers could form a
spurious technology association. An isolated follow-up guard preserves unknown
technology and source values; 31 fidelity/summary tests passed. Its scientific
summary was identical on all 25 frozen retained datasets and 6,437 sample rows.
A separate reporting follow-up adds explicit whole-conversion retry counts and
concise phase lifecycle messages; 78 benchmark/package/routing checks passed.
Both were prepared outside the active checkout. The platform guard also leaves
the final live scientific profile unchanged across 26 targets and 6,460 rows.
Follow-up scoring leaves missing, uncertain, conflicting and reference-ambiguous
pairs unscored (`agreement: null`); a run with no comparable decisions has no
agreement rate. Paused reports expose candidate volume, unstarted evaluation
coverage and the workload blocker. These reporting and summary changes were
accepted only after execution stopped, at TA `d11b2dd`; they do not alter the
frozen execution revision. The final TA suite passed **919 tests, with 4 skipped**;
GSK consumers passed **70 tests, with the source-pin assertion deferred until the
final documentation revision**. Later pin validation is recorded separately.


<a id="reliability-live-run"></a>
## New baseline: paused at the sample-volume gate

The saved query returned **20 publications and 22 supported discovery targets**.
Metadata expansion and verified alias consolidation produced **26 targets**,
matching the original reference inventory exactly. The first collection pause
held **6,330 rows / 3,354 distinct repository sample identifiers**, so both gates
passed. Native resume recovered missing metadata, raising the inventory to
**6,460 rows / 3,484 distinct sample identifiers**. The 6,437-row ceiling was
therefore exceeded before review. No rows, studies, mixed-cohort comparators or
reference-negative candidates were removed to fit it.

A read-only observer inspected the preserved checkpoints and verified the excess,
zero review checkpoints and zero model calls. It then sent SIGTERM to this run's
verified process. The existing CLI signal handler raised `KeyboardInterrupt` and
exited 130; no native `WorkloadPause` exception is claimed. `paused.json` links
that request and the final quiescent inventory; `complete-failure.json` and the
interrupted measurements remain intact. This stopped a repeated GSE137810
enrichment pass without waiting for all recovery work to finish. The checkpoint
still permits a later compatible continuation, but the fixed-revision runner
rejects changed source/configuration. Continuing requires an explicit revised
workload or a narrower query and an appropriately recorded run.

There is **no new completed atlas, thematic-review evaluation or harmonization
result**. All 26 candidates remain unreviewed, with null agreement scores. The
separately repaired frozen Atlas 1.2 is a validated replay of the original
baseline, not a newly reviewed atlas. No reference labels were used in filtering.
All 26 original assessments and their sealed hash remain unchanged; no new
candidate required an additional assessment.

| Live invocation | Wall seconds | Process-tree CPU seconds | Sampled peak RSS MiB |
| --- | ---: | ---: | ---: |
| Discovery, including saved evidence | 654.7 | 79.0 | 53.9 |
| Initial metadata collection, including inventory | 4,832.1 | 1,057.5 | 590.4 |
| Resume/recovery, interrupted at the observed gate | 644.0 | 261.0 | 508.9 |

The union of active invocation intervals is **6,130.6 seconds (102.2 minutes)**;
elapsed time from discovery start to interruption is **6,671.0 seconds (111.2
minutes)**, including **540.3 seconds between invocations**. Preparation, repair,
validation and subsequent reporting are separate. The nested measurement named
`review` records the 571.0-second resume call including upstream recovery; no
review model ran, so it is not a review-inference runtime. Nested timings and
memory peaks are not added.

GSE116622's expanded-family conversion took **2,187.7 seconds**, with **5,812
provider attempts and 2,101 preparation-cache hits**. GSE153960 took **1,777.9
seconds**, with **5,819 attempts and 2,918 preparation-cache hits**. Both produced
usable partial output. Existing within-conversion reuse avoids repeated work,
but overlapping related-study expansion across input conversions remains an
observed cost. Broader cross-input reuse is deferred until exact request identity
and unchanged provenance can be demonstrated; these timings alone do not prove
that arbitrary batch memoization is safe.

The latest metadata checkpoints contain **19 available, 2 retryable errors and
1 terminal error**. Availability does not imply complete conversion. Initial
GEO transfer failures were preserved and four were recovered before the pause;
the interrupted GSE137810 recovery and outstanding GSE124439 failure remain
explicit. E-MTAB-2141's undeclared protocol references remain a source validation
gap. Publication checkpoints contain **18 available and 2 retryable errors**;
full-text availability is reported separately from checkpoint availability.

The run made **zero generation and zero embedding calls**. No new model quality,
truncation rate or thinking-cost improvement can be measured from this pause.
The dated cost calculator and configuration are preserved, with unreported
usage left null; provider retrieval and local preparation/replay work still have
resource costs. The workload limits are not a monetary guarantee.


The collected target set contains 24 GEO and 2 ArrayExpress identities. Discovery
initially contains both GSE3112 and its E-GEOD-3112 mirror; verified alias merging
keeps provider provenance and alternative evidence, while 16 explicit parent/
subseries edges remain relationships. The 2,976 identifiers shared across
accessions are reported independently of the 6,460 rows. Donor counts and
unsupported-sample eligibility remain unknown. Six of the seven known eligible
reference accessions appeared in initial discovery; metadata expansion added
GSE151758, bringing the collected reference-positive coverage to seven of seven.
This measures coverage of the cited reference inventory, not exhaustive recall.

Latest whole-conversion outcomes are **16 complete, 3 partial and 3 failed with
unknown completeness**, separately from the checkpoint availability counts.
Publication evidence contains **15 full texts and 5 abstract-only records**;
none lacks both at this checkpoint. Two full-text retrieval failures and three
missing PMC identifiers explain the abstract-only coverage. The unsupported
inventory retains DRA017123, EGAS50000000310, PHS000424.V8.P2, SRP133158 and
ZENODO:10841902 without inventing sample counts.

| MSC terminal request-event scope | Requests / attempts | Transport retries |
| --- | ---: | ---: |
| GEO FTP | 45 | 0 |
| NCBI E-utilities | 6,542 | 0 |
| ENA Portal | 6,486 | 0 |
| BioStudies | 12 | 0 |

The **13,085** provider-event attempts reconcile exactly with conversion terminal
summaries. These are separate from **27 whole-conversion invocations and 5 logical
retries** identified by source/run ID, including the interrupted GSE137810
invocation. There were **5,024 preparation-cache hit events**. The run made no
ontology-response-cache lookup; reuse of prepared indexes is a different scope.

TA separately observed **47 HTTP calls**, **62 attempts** and **15 transport retries**.
Those scopes are retained independently instead of being merged with MSC calls.


The evidence root includes:

- [Offline benchmark report](../../myositis-reliability-20261118/benchmark_report.json), with complete stage/resource/provider/quality statistics and frozen execution configuration.
- [Workload pause](../../myositis-reliability-20261118/paused.json), [target inventory](../../myositis-reliability-20261118/complete-inventory.json) and [sample inventory](../../myositis-reliability-20261118/complete-sample-inventory.json).
- [Repaired frozen Atlas 1.2](../../myositis-reliability-20261118/replay/reprojected_atlas.json) and [projection audit](../../myositis-reliability-20261118/replay/audit.json).
- [Validation ledger](../../myositis-reliability-20261118/validation/validation_summary.json), [offline verification](../../myositis-reliability-20261118/validation/offline-1/validation.json) and [artifact manifest](../../myositis-reliability-20261118/artifact_manifest.json).

Offline reporting reads the quiescent checkpoint database with network connections
rejected and does not change its hash. The unfinished live run has no completion
envelope, so it is not eligible for completed-atlas reconstruction. Frozen-atlas
reconstruction and occurrence reconciliation are validated in the separate replay.
The final manifest hashes runtime evidence; the independent ontology inventory
hashes large cache files separately. Historical artifacts and shared cache contents
are preserved.

<a id="merge-review-repairs"></a>
## Merge-review repair verification

The follow-up repair keeps native Atlas 1.2 and preserves stored review criteria
through the native/legacy bridge. Historical `thematic_relevance` text supplies
reasoning only when explicit 1.2 reasoning is absent; unknown text remains
unknown. The [fidelity contract](codebase.md#atlas12-reliability) owns the behavior
and regression locations.

Scientific summaries and benchmark inventories now share complete-format global
sample accession matching and study qualification for local names, including
package-level studies. Repeated rows remain rows, shared global accessions remain
overlap, and unattributed local names remain unresolved. These are derived
reporting identities; source sample identifiers and donor uncertainty are
unchanged. Historical numbers above describe their original reporting revision;
fresh repair verification is kept separately in
[merge-review-fixes-20261118](../../merge-review-fixes-20261118/).

AC's existing event emitter isolates ordinary JSONL and logging sink failures,
attempts both sinks and counts their failures in memory. Successful validation,
bounded correction attempts and original safe errors survive failed diagnostics.
Async/futures cancellation, provider-policy interruption and process exit still
propagate. AC's existing generation-budget sections now describe the central
allowance and separate thinking configuration consistently.

Validation is offline and does not restart the paused live run. The new TA
regressions cover historical 1.0/1.1 reads, explicit 1.2 reasoning, absent text,
repeated TA/MSC round trips, local/global/misleading sample IDs, package studies,
unattributed rows and deterministic inventories. AC regressions exercise both
sinks through successful, corrected and exhausted responses plus cancellation.
Historical waivers and live-test skips remain distinct from passed checks.

The full offline suites pass **947 TA tests (4 skipped)** and **770 AC tests
(8 skipped)**. Focused MSC reader, transport, stream-recovery and serialization
checks pass **85 tests plus 3 subtests**; **68 GSK consumer/contract/documentation
checks** pass before source-pin acceptance. The fresh evidence directory retains
the expected-failing regressions and final suite logs, including the corrected
authors-header check. Local package builds use the existing environment with
dependency fetching disabled; no benchmark execution revision is rewritten.

Frozen verification exercises every saved review through three native/legacy
round trips and MSC strict reading, using disposable contract slices with
metadata bodies omitted. All five historical review texts survive; the five
reviews in the previously sealed 1.2 replay already lacked that text and remain
unknown. This check does not reconstruct missing evidence or publish an atlas
from those slices. All original sample rows are inventoried separately: summary
and benchmark agree on **6,437 rows / 3,461 identifiers** for the historical
atlas and **6,460 rows / 3,484 identifiers** for the paused candidates, with
**2,976 identifiers shared between accessions**. Source metadata hashes remain
unchanged.

An additional whole-payload round-trip attempt was stopped after **614 seconds**
while repeatedly canonicalizing unchanged metadata. Its interruption and timing
are retained, not counted as a passed check or a historical waiver. The affected
frozen review/identity checks took **6.8 seconds** for the historical artifact
and **13.9 seconds** for the 1.2 artifact. These are repair-validation timings,
separate from benchmark execution; the full offline suites and fixture-based
native contract checks above remain the compatibility gates.
