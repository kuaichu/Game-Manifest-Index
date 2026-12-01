"""Roles of auxiliary artifacts that do not describe game payload size."""

from collections.abc import Mapping
from typing import Any


SOPHON_MANIFEST_SOURCE_NAME = "HoYoPlay/Sophon manifest"


def is_sophon_manifest_resource(record: Mapping[str, Any], artifact: Mapping[str, Any]) -> bool:
    """Recognize explicit Sophon metadata resources alongside their file reference."""
    source = artifact.get("source")
    name = artifact.get("name")
    return (
        record.get("vendor") == "mihoyo"
        and record.get("platform") == "windows"
        and artifact.get("kind") == "resource"
        and artifact.get("component") == "resource"
        and isinstance(name, str)
        and name.startswith("sophon-manifests/")
        and isinstance(source, Mapping)
        and source.get("source_kind") == "official_sync"
        and source.get("source_name") == SOPHON_MANIFEST_SOURCE_NAME
        and any(
            isinstance(reference, Mapping) and reference.get("kind") == "chunk_manifest"
            for reference in record.get("references", [])
        )
    )
