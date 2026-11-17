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
reclassified as a biological negative. Stage wall/CPU measurements exclude
manual assessment pauses; process peak RSS is a high-water mark, not additive
across phases. The outer `complete` measurement overlaps its inner review and
harmonization measurements. Native resume can retry upstream stages, so phase
measurements are resume-to-pause elapsed time, rather than exclusive stage time.
Cache preparation is reported separately. Initial discovery HTTP attempts were
not instrumented; continuation HTTP counters and MSC conversion metrics have
separate coverage. OntoStore response-cache hits are instrumented; other internal
in-memory caches are not counted.

The report also exposes repository/provider coverage, retained sample identifiers,
mirrors, parent/subseries links, MSC preparation-cache hits, and per-accession
harmonization status with pending-review counts. A completed harmonization call
does not imply that every annotation is resolved.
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
`.dev/myositis-baseline-20261117/`. Scientific results and final validation will be
recorded here when execution completes; this initial harness commit does not
claim a completed atlas.
