"""Shared builders for atlas document v1."""


from ThematicAtlases.domain import (
    AtlasConfig,
    AtlasDocument,
    AtlasIdentity,
    AtlasRun,
    AtlasSummary,
    Dataset,
    DatasetStatus,
    Diagnostic,
    DiagnosticSeverity,
    Publication,
    RunStatus,
)


def _document() -> AtlasDocument:
    return AtlasDocument(
        atlas=AtlasIdentity(atlas_id="atlas-lung", title="Lung atlas", theme="lung"),
        run=AtlasRun(
            run_id="01JTEST",
            created_at="2026-07-31T13:39:54Z",
            config=AtlasConfig(
                queries=("lung fibrosis",),
                metadata_repositories=("geo",),
            ),
            status=RunStatus.COMPLETE,
        ),
        datasets=(
            Dataset(
                dataset_id="GSE1",
                source_repository="geo",
                source_ordinal=0,
                status=DatasetStatus.HARMONIZED,
                publication_ids=("PMID:1",),
                metadata={"accession": "GSE1"},
                diagnostics=(
                    Diagnostic(
                        code="metadata_note",
                        message="retained source value",
                        severity=DiagnosticSeverity.WARNING,
                    ),
                ),
            ),
        ),
        publications=(Publication(publication_id="PMID:1", title="Study"),),
        summary=AtlasSummary(
            dataset_count=1,
            publication_count=1,
            completed_dataset_count=1,
            failed_dataset_count=0,
        ),
    )
