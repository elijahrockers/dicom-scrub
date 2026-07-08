"""Tests for directory scanning, series grouping, and per-instance value aggregation.

Requires fixtures to be generated first:
    python fixtures/create_test_fixtures.py
"""

import os

import pytest

from dicom_scrub.scanner import build_actions_template, scan_directory
from dicom_scrub.models import TagAction

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures", "data")


def _fixtures():
    if not os.path.isdir(FIXTURES_DIR):
        pytest.skip("Fixtures not found (run fixtures/create_test_fixtures.py)")
    return FIXTURES_DIR


def _series_by_modality_and_count(report, modality, file_count):
    for s in report.series:
        if s.modality == modality and s.file_count == file_count:
            return s
    raise AssertionError(f"No {modality} series with {file_count} files in report")


def test_scan_groups_by_series_instance_uid_not_directory():
    report = scan_directory(_fixtures())
    # 3 series total, regardless of the patientN/Modality directory nesting used to store them.
    assert report.total_series == 3
    assert report.total_files == 6
    uids = {s.series_instance_uid for s in report.series}
    assert len(uids) == 3


def test_series_a_finds_comma_value_and_sequence_nested_tag():
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)

    by_keyword = {f.keyword: f for f in series_a.findings}
    assert "InstitutionName" in by_keyword
    assert by_keyword["InstitutionName"].values[0].value == "St. Mary's Hospital, Springfield"

    # Nested inside RequestAttributesSequence[0] — must still be found by the recursive walk.
    assert "RequestedProcedureDescription" in by_keyword
    nested = by_keyword["RequestedProcedureDescription"]
    assert nested.in_sequence_path == "RequestAttributesSequence[0]"
    assert nested.values[0].value == "Requested by Dr. Alice Requester"


def test_series_b_captures_per_instance_variance():
    report = scan_directory(_fixtures())
    series_b = _series_by_modality_and_count(report, "US", 2)

    by_keyword = {f.keyword: f for f in series_b.findings}
    operators = by_keyword["OperatorsName"]
    assert operators.has_variance is True
    values = {v.value for v in operators.values}
    assert values == {"Tech^Alice", "Tech^Bob"}
    for v in operators.values:
        assert v.instance_count == 1


def test_series_b_finds_private_tag_phi():
    report = scan_directory(_fixtures())
    series_b = _series_by_modality_and_count(report, "US", 2)

    private_findings = [f for f in series_b.findings if f.is_private]
    assert len(private_findings) == 2  # private creator block + the data element
    values = {v.value for f in private_findings for v in f.values}
    assert "PrivateNote^Contains^PatientData" in values


def test_series_c_is_single_instance_minimal():
    report = scan_directory(_fixtures())
    series_c = _series_by_modality_and_count(report, "CT", 1)
    keywords = {f.keyword for f in series_c.findings}
    assert "PatientName" in keywords
    assert series_c.file_count == 1


def test_scan_reports_no_errors_on_clean_fixtures():
    report = scan_directory(_fixtures())
    assert report.errors == []


def test_build_actions_template_dedupes_tag_across_sequence_positions():
    """A tag appearing both top-level and nested must collapse to a single manifest row —
    otherwise two rows for the same tag could disagree about whether to erase it."""
    report = scan_directory(_fixtures())
    manifest = build_actions_template(report)

    series_a = next(s for s in manifest.series if s.file_count == 3)
    tags = [t.tag for t in series_a.tags]
    assert len(tags) == len(set(tags)), "duplicate tag rows in actions template"


def test_build_actions_template_defaults_match_profile():
    report = scan_directory(_fixtures())
    manifest = build_actions_template(report)

    series_a = next(s for s in manifest.series if s.file_count == 3)
    patient_name = next(t for t in series_a.tags if t.keyword == "PatientName")
    assert patient_name.action == TagAction.BLANK  # PS3.15 default for PatientName

    series_b = next(s for s in manifest.series if s.file_count == 2)
    private_entry = next(t for t in series_b.tags if t.keyword == "Unknown")
    assert private_entry.action == TagAction.REMOVE  # private tags default to REMOVE
