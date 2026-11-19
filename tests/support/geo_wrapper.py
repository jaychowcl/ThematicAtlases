"""Shared builders for geo wrapper."""


from ThematicAtlases.wrappers.geo import GEOWrapper


def v2_package(accession: str = "GSE1") -> dict:
    return {
        "miniml_schema_version": "3.1",
        "source": {"format": "GEO MINiML"},
        "database": [],
        "organization": [],
        "contributor": [],
        "platform": [],
        "sample": [],
        "series": {"iid": accession, "accession": [{"value": accession}]},
    }


class FakeGEOWrapper(GEOWrapper):
    accessions: list[str] = []
    metadata_calls: list[str] = []
    accessions_to_gse: dict[str, str | None] = {
        "GSE1": "GSE1",
        "GSE2": "GSE2",
        "GSM1": "GSE1",
        "GDS1": "GSE1",
        "GPL1": None,
    }
    metadata_packages: dict[str, list[dict]] = {
        "GSE1": [v2_package("GSE1")],
    }

    def __init__(self, **kwargs):
        owner = self
        class InjectedConverter:
            def convert(self, accession, **options):
                from meta_standards_converter.converters.unified.contracts import ConversionBatchResult, ConversionItemResult
                return ConversionBatchResult([ConversionItemResult("input_1", accession,
                    execution="succeeded", completeness="complete", validation="valid", status="complete",
                    payload=owner.metadata_packages_for_test(accession))])
        super().__init__(converter=InjectedConverter(), **kwargs)

    def get_gse(self, accession: str) -> str | None:
        self.__class__.accessions.append(accession)
        return self.accessions_to_gse.get(accession)

    def metadata_packages_for_test(self, gse_accession: str) -> list[dict]:
        self.__class__.metadata_calls.append(gse_accession)
        return self.metadata_packages.get(gse_accession, [])
