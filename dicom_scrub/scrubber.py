"""Recursive PHI erasure — the write-side counterpart to `reader.py`'s recursive find.

Applying an action by tag means DICOM structure never hides an occurrence from erasure: this
walk visits the file-meta header, the top-level dataset, and every level of nested Sequences,
exactly like `reader.extract_findings`. A tag's action is looked up once per series and applied
to *every* occurrence of that tag, wherever it appears — matching how PS3.15 action codes are
actually defined (per-attribute, not per-occurrence-path) and avoiding the "which row wins"
ambiguity a path-scoped action table would introduce.
"""

import os

from pydicom.dataset import Dataset
from pydicom.tag import Tag
from pydicom.uid import generate_uid

from .models import SeriesAction, TagAction, TagActionEntry

_NUMERIC_VRS = {"US", "UL", "SS", "SL", "FL", "FD", "OB", "OW", "AT", "UN"}

_DUMMY_BY_VR = {
    "DA": "19000101",
    "TM": "000000",
    "DT": "19000101000000",
    "PN": "ANONYMOUS",
}
_DEFAULT_DUMMY = "ANONYMIZED"


def _dummy_for_vr(vr: str) -> str:
    return _DUMMY_BY_VR.get(vr, _DEFAULT_DUMMY)


def _set_blank(parent: Dataset, tag: Tag) -> None:
    """Set a VR-appropriate empty value. Falls back to deletion if the VR can't hold ''."""
    try:
        parent[tag].value = ""
    except Exception:
        del parent[tag]


def _set_replace(parent: Dataset, tag: Tag, replace_value: str | None) -> None:
    elem = parent[tag]
    value = replace_value if replace_value is not None else _dummy_for_vr(elem.VR)
    try:
        elem.value = value
    except Exception:
        elem.value = str(value)


def _remap_uid(parent: Dataset, tag: Tag, uid_map: dict[str, str]) -> None:
    elem = parent[tag]
    original = str(elem.value)
    if not original:
        return
    if original not in uid_map:
        uid_map[original] = generate_uid()
    elem.value = uid_map[original]


def _walk_and_collect(
    ds: Dataset,
    action_lookup: dict[str, TagActionEntry],
    jobs: list[tuple[Dataset, Tag, TagActionEntry]],
) -> None:
    for element in list(ds):  # snapshot: we mutate `ds` in a later pass
        tag = element.tag
        if element.VR == "SQ":
            for item in element.value or []:
                _walk_and_collect(item, action_lookup, jobs)
            continue
        tag_hex = f"{tag.group:04X},{tag.element:04X}"
        entry = action_lookup.get(tag_hex)
        if entry is not None and entry.action != TagAction.KEEP:
            jobs.append((ds, tag, entry))


def apply_actions(
    ds: Dataset,
    series_action: SeriesAction,
    remap_uids: bool = False,
    uid_map: dict[str, str] | None = None,
) -> tuple[int, int, int]:
    """Apply `series_action`'s per-tag decisions to `ds` in place.

    Returns (tags_erased, tags_replaced, tags_remapped). `tags_erased` counts both REMOVE and
    BLANK, since both eliminate the identifying value (one deletes the element, one empties it).

    `remap_uids` is a manifest-wide toggle: a REMAP_UID action is a no-op unless it's on, even if
    an individual tag entry requests it — this mirrors the CLI's `--remap-uids` opt-in and keeps
    UID remapping from ever happening by accident.
    """
    if uid_map is None:
        uid_map = {}
    action_lookup = {entry.tag: entry for entry in series_action.tags}

    jobs: list[tuple[Dataset, Tag, TagActionEntry]] = []
    file_meta = getattr(ds, "file_meta", None)
    if file_meta is not None:
        _walk_and_collect(file_meta, action_lookup, jobs)
    _walk_and_collect(ds, action_lookup, jobs)

    erased = replaced = remapped = 0
    for parent, tag, entry in jobs:
        if tag not in parent:
            continue  # already removed by an earlier job in this pass (defensive, shouldn't happen)
        action = entry.action
        if action == TagAction.REMOVE:
            del parent[tag]
            erased += 1
        elif action == TagAction.BLANK:
            _set_blank(parent, tag)
            erased += 1
        elif action == TagAction.REPLACE:
            _set_replace(parent, tag, entry.replace_value)
            replaced += 1
        elif action == TagAction.REMAP_UID:
            if not remap_uids:
                continue
            _remap_uid(parent, tag, uid_map)
            remapped += 1
    return erased, replaced, remapped


def save_scrubbed(ds: Dataset, out_path: str) -> None:
    """Write `ds` to `out_path`, creating parent directories as needed."""
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    try:
        ds.save_as(out_path, enforce_file_format=True)
    except TypeError:
        # Older pydicom (<3.0) doesn't have enforce_file_format.
        ds.save_as(out_path, write_like_original=False)
