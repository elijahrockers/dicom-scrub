"""Pydantic models for DICOM PHI scan reports and scrub actions manifests.

Two families of models live here, and they are deliberately kept separate:

- Scan/report models (`TagFinding`, `SeriesRecord`, `ScanReport`) describe what was *found*.
  They are written to `report.csv` / `report.jsonl` / `index.json` and are never parsed back in.
- Actions models (`TagActionEntry`, `SeriesAction`, `ActionsManifest`) describe what a human
  decided to *do* about it. This is the only input `apply` consumes. Keeping this separate from
  the report format is what makes edits unambiguous: no CSV comma-splitting, no reconstructing
  intent from a spreadsheet cell.
"""

from enum import Enum

from pydantic import BaseModel, Field


class TagAction(str, Enum):
    """What to do with a PHI-candidate tag at apply time."""

    KEEP = "keep"
    BLANK = "blank"  # set to a VR-appropriate empty value, element stays present
    REMOVE = "remove"  # delete the element entirely
    REPLACE = "replace"  # set to `replace_value`
    REMAP_UID = "remap_uid"  # consistently remap a UID value (only if manifest.remap_uids)


class TagValue(BaseModel):
    """One distinct value observed for a tag within a series, and how many instances had it."""

    value: str
    instance_count: int


class TagFinding(BaseModel):
    """A PHI-candidate element found somewhere in a series (top-level, sequence, or private)."""

    tag: str  # "0010,0010" hex group,element
    keyword: str  # DICOM keyword, or "Unknown" for unrecognized private tags
    vr: str
    is_private: bool = False
    in_sequence_path: str | None = None  # e.g. "RequestAttributesSequence[0]" or None if top-level
    values: list[TagValue]  # distinct values across all instances in the series

    @property
    def has_variance(self) -> bool:
        """True if instances within the series disagree on this tag's value."""
        return len(self.values) > 1


class SeriesRecord(BaseModel):
    """One DICOM series: its identity, member files, and PHI findings."""

    series_instance_uid: str
    study_instance_uid: str
    sop_class_uid: str | None = None
    modality: str | None = None
    patient_id: str | None = None
    files: list[str]  # absolute paths, in the source tree
    findings: list[TagFinding]

    @property
    def file_count(self) -> int:
        return len(self.files)


class FileError(BaseModel):
    """A per-file error encountered during scan or apply."""

    filepath: str
    error: str


class ScanReport(BaseModel):
    """Complete PHI scan report for a directory."""

    source_dir: str
    series: list[SeriesRecord]
    errors: list[FileError] = Field(default_factory=list)

    @property
    def total_series(self) -> int:
        return len(self.series)

    @property
    def total_files(self) -> int:
        return sum(s.file_count for s in self.series)

    @property
    def total_findings(self) -> int:
        return sum(len(s.findings) for s in self.series)


# --- Actions manifest (apply input) -----------------------------------------------------------


class TagActionEntry(BaseModel):
    """A human decision for one tag within one series.

    `keyword`, `vr`, and `values` are carried along from the scan report purely as review context
    for whoever is editing the manifest by hand — apply only reads `tag` and `action`
    (and `replace_value` when action is `replace`).
    """

    tag: str
    keyword: str = ""
    action: TagAction = TagAction.KEEP
    replace_value: str | None = None
    vr: str = ""
    values: list[str] = Field(default_factory=list)


class SeriesAction(BaseModel):
    """Human decisions for one series: drop it entirely, or act on specific tags."""

    series_instance_uid: str
    modality: str | None = None
    file_count: int | None = None
    remove_series: bool = False
    tags: list[TagActionEntry] = Field(default_factory=list)

    def action_for(self, tag: str) -> TagActionEntry | None:
        for entry in self.tags:
            if entry.tag == tag:
                return entry
        return None


class ActionsManifest(BaseModel):
    """The complete set of human scrub decisions for a scanned directory."""

    remap_uids: bool = False
    series: list[SeriesAction] = Field(default_factory=list)

    def action_for_series(self, series_instance_uid: str) -> SeriesAction | None:
        for s in self.series:
            if s.series_instance_uid == series_instance_uid:
                return s
        return None


# --- Apply / verify results --------------------------------------------------------------------


class ApplyFileResult(BaseModel):
    source_path: str
    output_path: str | None  # None if the file was dropped (removed series)
    series_instance_uid: str
    tags_erased: int
    tags_replaced: int
    tags_remapped: int


class ApplyResult(BaseModel):
    source_dir: str
    output_dir: str
    files: list[ApplyFileResult] = Field(default_factory=list)
    series_removed: list[str] = Field(default_factory=list)
    errors: list[FileError] = Field(default_factory=list)

    @property
    def files_written(self) -> int:
        return sum(1 for f in self.files if f.output_path is not None)

    @property
    def files_skipped(self) -> int:
        return sum(1 for f in self.files if f.output_path is None)


class ResidualFinding(BaseModel):
    """A finding from `verify` proving an erasure did not actually take effect."""

    filepath: str
    series_instance_uid: str
    tag: str
    keyword: str
    expected_action: TagAction
    residual_value: str


class VerifyResult(BaseModel):
    checked_dir: str
    files_checked: int
    residual_findings: list[ResidualFinding] = Field(default_factory=list)
    errors: list[FileError] = Field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return len(self.residual_findings) == 0 and len(self.errors) == 0
