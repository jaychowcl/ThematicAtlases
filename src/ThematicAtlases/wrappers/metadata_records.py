"""Whole-record metadata selection shared by GEO and verified-alias merging."""
from copy import deepcopy
import hashlib
import json


def _fields(record):
    return {key for key in record if (key.startswith('metadata_') and key not in {'metadata_alternatives', 'metadata_conflicts'})
            or key in {'accession_metadata', 'accession_repository', 'source_datalink_id', 'diagnostics'}}


def _evidence(record):
    return {key: deepcopy(record[key]) for key in _fields(record)}


def merge_metadata_evidence(first, later):
    """Select payload and provenance together; discovery links stay caller-owned."""
    def quality(record):
        payload = record.get('accession_metadata')
        encoded = json.dumps(payload, sort_keys=True, default=str)
        return (bool(payload), record.get('metadata_status') == 'available',
                (record.get('metadata_conversion') or {}).get('outcome', {}).get('validation') == 'valid',
                len(encoded), hashlib.sha256(encoded.encode()).hexdigest())
    winner = max((first, later), key=quality)
    merged = dict(first)
    for key in _fields(first) | _fields(later):
        merged.pop(key, None)
    merged.update(_evidence(winner))
    alternatives = []
    for record in (first, later):
        for candidate in [*(record.get('metadata_alternatives') or []),
                          {'datalink_id': record.get('datalink_id'), **_evidence(record)}]:
            if candidate.get('accession_metadata') and candidate['accession_metadata'] != winner.get('accession_metadata') and candidate not in alternatives:
                alternatives.append(deepcopy(candidate))
    if alternatives:
        merged['metadata_alternatives'] = sorted(alternatives, key=lambda v: json.dumps(v, sort_keys=True, default=str))
        merged['metadata_conflicts'] = True
    else:
        merged.pop('metadata_alternatives', None)
        merged.pop('metadata_conflicts', None)
    return merged
