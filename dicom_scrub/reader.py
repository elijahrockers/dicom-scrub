"""Recursive PHI-candidate extraction from a pydicom Dataset.

This is the direct fix for the "unreachable tags" bug class: the walk covers the top-level
dataset, the file-meta header, and every level of nested Sequences — not just a flat top-level
tag list. `scrubber.py` uses the same recursive walk pattern so anything `reader` can find,
`scrubber` can also reach and erase.
"""

from dataclasses import dataclass

from pydicom.dataset import Dataset
from pydicom.tag import Tag

from .deid_profile import is_phi_tag, keyword_for


@dataclass(frozen=True)
class FoundTag:
    """One PHI-candidate element found in a single instance (file)."""

    tag: Tag
    keyword: str
    vr: str
    value_str: str
    is_private: bool
    in_sequence_path: str | None  # e.g. "RequestAttributesSequence[0]", None if top-level


def _value_to_str(value) -> str:
    """Render an element value as a display string, stable across VMs and VR types."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "\\".join(str(v) for v in value)
    return str(value)


def _walk_dataset(ds: Dataset, path: str | None, out: list[FoundTag]) -> None:
    for element in ds:
        tag: Tag = element.tag
        if element.VR == "SQ":
            # Recurse into each item of the sequence, PHI or not — PHI can live several
            # levels deep (e.g. RequestAttributesSequence[0].RequestedProcedureDescription).
            keyword = keyword_for(tag) or element.keyword or "UnknownSequence"
            for idx, item in enumerate(element.value or []):
                child_path = f"{keyword}[{idx}]"
                full_path = f"{path}.{child_path}" if path else child_path
                _walk_dataset(item, full_path, out)
            continue

        if not is_phi_tag(tag):
            continue

        keyword = keyword_for(tag) or element.keyword or ""
        out.append(
            FoundTag(
                tag=tag,
                keyword=keyword,
                vr=element.VR or "",
                value_str=_value_to_str(element.value),
                is_private=tag.is_private,
                in_sequence_path=path,
            )
        )


def extract_findings(ds: Dataset) -> list[FoundTag]:
    """Recursively collect PHI-candidate elements from `ds`, including file-meta and sequences."""
    found: list[FoundTag] = []
    file_meta = getattr(ds, "file_meta", None)
    if file_meta is not None:
        _walk_dataset(file_meta, None, found)
    _walk_dataset(ds, None, found)
    return found
