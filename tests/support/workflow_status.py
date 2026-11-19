"""Shared builders for workflow status."""


from meta_standards_converter.runtime_contracts import (
    CompletenessStatus,
    EvidenceConfidence,
    ExecutionStatus,
    OperationStatusV2,
    PublicationDisposition,
    ValidationStatus,
)


SUCCESS_STATUS = OperationStatusV2(
    execution=ExecutionStatus.SUCCEEDED,
    completeness=CompletenessStatus.COMPLETE,
    evidence_confidence=EvidenceConfidence.HIGH,
    validation=ValidationStatus.VALID,
    publication=PublicationDisposition.PUBLISHABLE,
    terminal_reason="harmonization_complete",
).to_dict()
