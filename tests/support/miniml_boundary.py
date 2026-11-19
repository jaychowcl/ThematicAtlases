"""Shared builders for miniml boundary."""

from __future__ import annotations


def package_mapping(iid: str = "GSE1") -> dict:
    return {
        "miniml_schema_version": "3.1",
        "source": {"format": "test"},
        "database": [],
        "organization": [],
        "contributor": [],
        "platform": [],
        "sample": [],
        "series": {"iid": iid},
    }
