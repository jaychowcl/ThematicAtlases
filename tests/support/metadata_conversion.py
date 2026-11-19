"""Shared builders for metadata conversion."""


from meta_standards_converter.converters.unified.contracts import ConversionBatchResult, ConversionItemResult


def package(accession):
    return {"miniml_schema_version": "3.0", "source": {"format": "GEO MINiML"},
            "database": [], "organization": [], "contributor": [], "platform": [],
            "sample": [], "series": {"iid": accession, "accession": [{"value": accession}]}}


def outcome(*accessions, partial=False):
    return ConversionBatchResult([ConversionItemResult(
        "input_1", "GSE1", status="partial" if partial else "complete",
        execution="succeeded", completeness="partial" if partial else "complete",
        validation="valid", payload=[package(a) for a in accessions])])


class Converter:
    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.calls = []

    def convert(self, accession, **kwargs):
        self.calls.append((accession, kwargs))
        value = next(self.outcomes)
        if isinstance(value, BaseException):
            raise value
        return value
