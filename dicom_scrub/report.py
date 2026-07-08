"""Human-review report output (CSV + JSONL) and the actions.yaml manifest (de)serializer.

The report is read-only: it is written for a human to review and is never parsed back in. This
is the fix for the CSV-comma-collision bug class — since apply consumes only `actions.yaml`
(structured YAML/JSON, one decision per tag per series), nothing downstream depends on getting a
comma-joined CSV cell back out correctly.
"""

import csv as csv_module
import json

import yaml

from .models import ActionsManifest, ScanReport, SeriesRecord

ACTIONS_YAML_HEADER = """\
# dicom-scrub actions manifest
#
# Edit `action` per tag, then run:
#   dicom-scrub apply --source SRC --actions actions.yaml --out OUT --verify
#
# action values:
#   keep       - leave the tag untouched
#   blank      - empty the value, element stays present (VR-appropriate empty)
#   remove     - delete the element entirely
#   replace    - set to `replace_value` (or a generic dummy if replace_value is null)
#   remap_uid  - consistently remap this UID (only takes effect with remap_uids: true below,
#                or --remap-uids on the CLI)
#
# Set `remove_series: true` on a series to drop all of its files from the output entirely.
#
# `keyword`, `vr`, and `values` are read-only context from the scan — apply ignores them.
# A tag is applied wherever it occurs (top-level or nested in any sequence), so there is only
# one row per tag per series even if the scan found it in multiple places.
"""


def _merge_findings_by_tag(record: SeriesRecord) -> dict[str, dict]:
    """Merge a series' findings (which may include the same tag at multiple sequence
    positions) into one entry per tag — matching how actions are applied at scrub time."""
    merged: dict[str, dict] = {}
    for finding in record.findings:
        entry = merged.setdefault(finding.tag, {"keyword": finding.keyword, "values": {}})
        for v in finding.values:
            entry["values"][v.value] = entry["values"].get(v.value, 0) + v.instance_count
    return merged


def _format_cell(values: dict[str, int]) -> str:
    """Render a tag's merged values for a CSV cell. csv.writer handles quoting/escaping of any
    embedded commas or quotes in a value automatically — we never hand-join with commas."""
    if not values:
        return ""
    if len(values) == 1:
        return next(iter(values))
    ordered = sorted(values.items(), key=lambda kv: -kv[1])
    return "; ".join(f"{value} (×{count})" for value, count in ordered)


def write_csv(report: ScanReport, path: str) -> None:
    """Write a wide-format report: one row per series, one column per distinct PHI tag seen
    anywhere in the scan. This is a review artifact only — `apply` never reads it back."""
    per_series_merged = [_merge_findings_by_tag(s) for s in report.series]

    tag_keyword: dict[str, str] = {}
    for merged in per_series_merged:
        for tag, entry in merged.items():
            tag_keyword.setdefault(tag, entry["keyword"])
    ordered_tags = sorted(tag_keyword, key=lambda t: (tag_keyword[t], t))

    fixed_columns = [
        "SeriesInstanceUID",
        "StudyInstanceUID",
        "Modality",
        "PatientID",
        "SOPClassUID",
        "FileCount",
    ]
    tag_columns = [f"{tag_keyword[t]} ({t})" for t in ordered_tags]

    with open(path, "w", newline="") as f:
        writer = csv_module.writer(f)
        writer.writerow([*fixed_columns, *tag_columns])
        for record, merged in zip(report.series, per_series_merged, strict=True):
            row = [
                record.series_instance_uid,
                record.study_instance_uid,
                record.modality or "",
                record.patient_id or "",
                record.sop_class_uid or "",
                record.file_count,
            ]
            for tag in ordered_tags:
                row.append(_format_cell(merged.get(tag, {}).get("values", {})))
            writer.writerow(row)


def write_jsonl(report: ScanReport, path: str) -> None:
    """Write one JSON object per series — full findings detail, including sequence paths."""
    with open(path, "w") as f:
        for record in report.series:
            f.write(record.model_dump_json() + "\n")
        for err in report.errors:
            f.write(json.dumps({"error": err.model_dump()}) + "\n")


def write_index(report: ScanReport, path: str) -> None:
    """Write a lightweight SeriesInstanceUID -> file list index. Informational only — `apply`
    always re-derives series membership by reading SeriesInstanceUID off each file directly,
    so a stale or missing index.json can never cause a mismatch at apply time."""
    index = {
        record.series_instance_uid: {
            "modality": record.modality,
            "study_instance_uid": record.study_instance_uid,
            "files": record.files,
        }
        for record in report.series
    }
    with open(path, "w") as f:
        json.dump(index, f, indent=2)


def write_actions_yaml(manifest: ActionsManifest, path: str) -> None:
    body = yaml.safe_dump(
        manifest.model_dump(mode="json"),
        sort_keys=False,
        default_flow_style=False,
        width=100,
    )
    with open(path, "w") as f:
        f.write(ACTIONS_YAML_HEADER)
        f.write(body)


def read_actions_manifest(path: str) -> ActionsManifest:
    """Load an actions manifest. Accepts YAML or JSON — yaml.safe_load parses both."""
    with open(path) as f:
        data = yaml.safe_load(f)
    return ActionsManifest.model_validate(data or {})
