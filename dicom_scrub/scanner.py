"""Directory-level scan orchestration: walk, read, group by SeriesInstanceUID, aggregate."""

import logging
import os
from collections import defaultdict

import pydicom
from pydicom.errors import InvalidDicomError

from .deid_profile import recommended_action
from .models import (
    ActionsManifest,
    FileError,
    ScanReport,
    SeriesAction,
    SeriesRecord,
    TagActionEntry,
    TagFinding,
    TagValue,
)
from .reader import extract_findings

logger = logging.getLogger(__name__)


def walk_files(root: str, follow_symlinks: bool = False):
    """Recursively yield file paths under `root` using os.scandir (no extension filtering —
    DICOM files routinely have no extension or a non-standard one)."""
    try:
        entries = os.scandir(root)
    except (PermissionError, FileNotFoundError) as exc:
        logger.warning("Cannot list %s: %s", root, exc)
        return
    with entries:
        for entry in entries:
            try:
                if entry.is_file(follow_symlinks=follow_symlinks):
                    yield entry.path
                elif entry.is_dir(follow_symlinks=follow_symlinks):
                    yield from walk_files(entry.path, follow_symlinks)
            except OSError as exc:
                logger.warning("Cannot stat %s: %s", entry.path, exc)


def read_dicom(path: str) -> pydicom.Dataset | None:
    """Read a file as DICOM, returning None (silently) if it isn't one."""
    try:
        return pydicom.dcmread(path, stop_before_pixels=True, force=False)
    except (InvalidDicomError, OSError):
        return None


# Internal per-series accumulator, keyed by (tag_hex, in_sequence_path) so the same tag
# appearing at two different sequence positions is tracked as two distinct findings.
class _SeriesAccumulator:
    def __init__(self):
        self.study_instance_uid: str | None = None
        self.sop_class_uid: str | None = None
        self.modality: str | None = None
        self.patient_id: str | None = None
        self.files: list[str] = []
        # (tag_hex, in_sequence_path) -> {"keyword", "vr", "is_private", "values": {value_str: count}}
        self.findings: dict[tuple[str, str | None], dict] = {}

    def add_instance(self, path: str, ds: pydicom.Dataset) -> None:
        self.files.append(path)
        if self.study_instance_uid is None:
            self.study_instance_uid = str(getattr(ds, "StudyInstanceUID", "") or "") or None
        if self.sop_class_uid is None:
            self.sop_class_uid = str(getattr(ds, "SOPClassUID", "") or "") or None
        if self.modality is None:
            self.modality = str(getattr(ds, "Modality", "") or "") or None
        if self.patient_id is None:
            self.patient_id = str(getattr(ds, "PatientID", "") or "") or None

        for found in extract_findings(ds):
            tag_hex = f"{found.tag.group:04X},{found.tag.element:04X}"
            key = (tag_hex, found.in_sequence_path)
            entry = self.findings.setdefault(
                key,
                {
                    "keyword": found.keyword,
                    "vr": found.vr,
                    "is_private": found.is_private,
                    "in_sequence_path": found.in_sequence_path,
                    "values": defaultdict(int),
                },
            )
            entry["values"][found.value_str] += 1

    def to_series_record(self, series_instance_uid: str) -> SeriesRecord:
        findings: list[TagFinding] = []
        for (tag_hex, _path), entry in sorted(self.findings.items()):
            values = [
                TagValue(value=v, instance_count=c)
                for v, c in sorted(entry["values"].items(), key=lambda kv: -kv[1])
            ]
            findings.append(
                TagFinding(
                    tag=tag_hex,
                    keyword=entry["keyword"],
                    vr=entry["vr"],
                    is_private=entry["is_private"],
                    in_sequence_path=entry["in_sequence_path"],
                    values=values,
                )
            )
        return SeriesRecord(
            series_instance_uid=series_instance_uid,
            study_instance_uid=self.study_instance_uid or "",
            sop_class_uid=self.sop_class_uid,
            modality=self.modality,
            patient_id=self.patient_id,
            files=sorted(self.files),
            findings=findings,
        )


def scan_directory(source_dir: str, follow_symlinks: bool = False) -> ScanReport:
    """Recursively scan `source_dir`, grouping DICOM instances into series and collecting
    PHI-candidate findings per series."""
    accumulators: dict[str, _SeriesAccumulator] = {}
    errors: list[FileError] = []

    for path in walk_files(source_dir, follow_symlinks):
        try:
            ds = read_dicom(path)
        except Exception as exc:  # noqa: BLE001 - keep scanning even if one file is corrupt
            errors.append(FileError(filepath=path, error=str(exc)))
            continue
        if ds is None:
            continue  # not a DICOM file, skip silently

        series_uid = str(getattr(ds, "SeriesInstanceUID", "") or "")
        if not series_uid:
            errors.append(
                FileError(filepath=path, error="Missing SeriesInstanceUID; cannot group")
            )
            continue

        accumulators.setdefault(series_uid, _SeriesAccumulator()).add_instance(path, ds)

    series = [
        acc.to_series_record(series_uid)
        for series_uid, acc in sorted(accumulators.items())
    ]
    return ScanReport(source_dir=source_dir, series=series, errors=errors)


def build_actions_template(report: ScanReport) -> ActionsManifest:
    """Build a pre-populated actions manifest from a scan report, defaulting every finding to
    its PS3.15-recommended action. The user edits this file before running `apply`.

    A tag is deduplicated across sequence positions into a single manifest row: DICOM
    de-identification action codes apply per-attribute, not per-occurrence-path, so a tag found
    both top-level and nested three levels deep still gets exactly one action decision — never
    two rows that could disagree about the same erasure. (The CSV/JSONL report still shows every
    occurrence separately, including its sequence path, for full review visibility.)
    """
    from pydicom.tag import Tag

    series_actions = []
    for record in report.series:
        merged: dict[str, TagActionEntry] = {}
        for finding in record.findings:
            existing = merged.get(finding.tag)
            if existing is not None:
                for v in finding.values:
                    if v.value not in existing.values:
                        existing.values.append(v.value)
                continue
            group_hex, element_hex = finding.tag.split(",")
            tag_obj = Tag(int(group_hex, 16), int(element_hex, 16))
            merged[finding.tag] = TagActionEntry(
                tag=finding.tag,
                keyword=finding.keyword,
                vr=finding.vr,
                values=[v.value for v in finding.values],
                action=recommended_action(tag_obj),
            )
        tag_entries = list(merged.values())
        series_actions.append(
            SeriesAction(
                series_instance_uid=record.series_instance_uid,
                modality=record.modality,
                file_count=record.file_count,
                remove_series=False,
                tags=tag_entries,
            )
        )
    return ActionsManifest(remap_uids=False, series=series_actions)
