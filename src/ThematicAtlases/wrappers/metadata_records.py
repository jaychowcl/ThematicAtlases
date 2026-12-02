"""Whole-record metadata selection shared by GEO and verified-alias merging."""
from copy import deepcopy
from functools import cmp_to_key
from itertools import zip_longest
import json

from ThematicAtlases.runtime.conversion_records import (
    SOURCE, package_order, record_package, source_package_order,
)


def _fields(record):
    return {key for key in record if (key.startswith('metadata_') and key not in {'metadata_alternatives', 'metadata_conflicts'})
            or key in {SOURCE, 'accession_metadata', 'accession_repository', 'source_datalink_id', 'diagnostics'}}


def _evidence(record):
    return {key: deepcopy(record[key]) for key in _fields(record)}


def _quality(record):
    source = record.get(SOURCE)
    order = source_package_order(source) if source else package_order(record.get("accession_metadata"))
    return (bool(record.get("accession_metadata")), record.get("metadata_status") == "available",
            (record.get("metadata_conversion") or {}).get("outcome", {}).get("validation") == "valid", *order)


def _same_package(left, right):
    if left is right or left.get(SOURCE) is not None and left[SOURCE] == right.get(SOURCE):
        return True
    if left.get(SOURCE) and right.get(SOURCE) and source_package_order(left[SOURCE]) == source_package_order(right[SOURCE]):
        return True
    return record_package(left) == record_package(right)


def _ordered_chunks(record):
    """The existing sorted JSON tie-break, without building an entire evidence string."""
    encoder = json.JSONEncoder(sort_keys=True, default=str)
    source = record.get(SOURCE)

    def pieces():
        yield "{"
        for index, key in enumerate(sorted(record.keys() - {SOURCE})):
            if index:
                yield ", "
            yield encoder.encode(key) + ": "
            if source and key == "accession_metadata":
                value = source.package()
            elif source and key == "metadata_conversion":
                with source.output_receipt() as receipt:
                    yield from encoder.iterencode(receipt)
                continue
            else:
                value = record[key]
            yield from encoder.iterencode(value)
            del value
        yield "}"

    buffer = ""
    for piece in pieces():
        if len(buffer) + len(piece) < 32768:
            buffer += piece
            continue
        piece = buffer + piece
        stop = len(piece) - len(piece) % 32768
        for start in range(0, stop, 32768):
            yield piece[start:start + 32768]
        buffer = piece[stop:]
    if buffer:
        yield buffer


def _order_alternatives(left, right):
    for a, b in zip_longest(_ordered_chunks(left), _ordered_chunks(right), fillvalue=""):
        if a != b:
            return -1 if a < b else 1
    return 0


def merge_metadata_evidence(first, later):
    """Select payload and provenance together; discovery links stay caller-owned."""
    if first.get(SOURCE) is not None and first[SOURCE] == later.get(SOURCE):
        winner = first
    else:
        winner = max((first, later), key=_quality)
    merged = dict(first)
    for key in _fields(first) | _fields(later):
        merged.pop(key, None)
    merged.update(_evidence(winner))
    alternatives = []
    equivalent_studies = {}
    for record in (first, later):
        for candidate in [*(record.get('metadata_alternatives') or []),
                          {'datalink_id': record.get('datalink_id'), **_evidence(record)}]:
            if not candidate.get("accession_metadata"):
                continue
            if _same_package(candidate, winner):
                from ThematicAtlases.runtime.review_metadata import projected_attempt
                source = projected_attempt(candidate)
                if source:
                    equivalent_studies[source[0]] = source[1]
                    equivalent_studies.update(getattr(candidate.get("metadata_conversion"), "equivalent_studies", {}))
            else:
                if not any(candidate == existing or _order_alternatives(candidate, existing) == 0
                           for existing in alternatives):
                    alternatives.append(deepcopy(candidate))
    receipt = merged.get("metadata_conversion")
    if equivalent_studies and hasattr(receipt, "key"):
        receipt.equivalent_studies = equivalent_studies
    if alternatives:
        merged['metadata_alternatives'] = sorted(alternatives, key=cmp_to_key(_order_alternatives))
        merged['metadata_conflicts'] = True
    else:
        merged.pop('metadata_alternatives', None)
        merged.pop('metadata_conflicts', None)
    return merged
