"""Regression tests for the scrubber — the core of what the original CSV-round-trip tool
got wrong. Each test targets one specific bug class from the prior implementation:

  - a top-level tag not being erased
  - a tag nested inside a Sequence not being reachable at all
  - a private tag not being reachable at all
  - a value containing a comma breaking downstream processing
  - remove_series silently leaving files behind
  - a deliberately-skipped erasure not being caught (verify's whole purpose)

Requires fixtures to be generated first:
    python fixtures/create_test_fixtures.py
"""

import os

import pydicom
import pytest
from pydicom.tag import Tag

from dicom_scrub.cli import _verify_directory
from dicom_scrub.models import ActionsManifest, SeriesAction, TagAction, TagActionEntry
from dicom_scrub.scanner import scan_directory
from dicom_scrub.scrubber import apply_actions, save_scrubbed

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


def test_remove_erases_top_level_tag():
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)
    path = series_a.files[0]
    ds = pydicom.dcmread(path, stop_before_pixels=True)

    series_action = SeriesAction(
        series_instance_uid=series_a.series_instance_uid,
        tags=[TagActionEntry(tag="0010,0010", keyword="PatientName", action=TagAction.REMOVE)],
    )
    erased, replaced, remapped = apply_actions(ds, series_action)

    assert erased == 1
    assert "PatientName" not in ds


def test_remove_erases_sequence_nested_tag():
    """PHI inside RequestAttributesSequence must be reachable — this was invisible to a
    flat top-level tag scan in the original implementation."""
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)
    path = series_a.files[0]
    ds = pydicom.dcmread(path, stop_before_pixels=True)

    assert "RequestedProcedureDescription" in ds.RequestAttributesSequence[0]

    series_action = SeriesAction(
        series_instance_uid=series_a.series_instance_uid,
        tags=[
            TagActionEntry(
                tag="0032,1060", keyword="RequestedProcedureDescription", action=TagAction.REMOVE
            )
        ],
    )
    erased, _, _ = apply_actions(ds, series_action)

    assert erased == 1
    assert "RequestedProcedureDescription" not in ds.RequestAttributesSequence[0]


def test_remove_erases_private_tag():
    """Private tags (odd group number) have no standard dictionary entry and were the other
    class of tag the original flat scan couldn't reach."""
    report = scan_directory(_fixtures())
    series_b = _series_by_modality_and_count(report, "US", 2)
    path = series_b.files[0]
    ds = pydicom.dcmread(path, stop_before_pixels=True)

    private_tag = Tag(0x0009, 0x1001)
    assert private_tag in ds

    series_action = SeriesAction(
        series_instance_uid=series_b.series_instance_uid,
        tags=[TagActionEntry(tag="0009,1001", keyword="Unknown", action=TagAction.REMOVE)],
    )
    erased, _, _ = apply_actions(ds, series_action)

    assert erased == 1
    assert private_tag not in ds


def test_comma_containing_value_erased_cleanly():
    """A comma in the value (e.g. 'St. Mary's Hospital, Springfield') must not confuse erasure —
    this is what broke the original CSV-cell-based apply step."""
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)
    path = series_a.files[0]
    ds = pydicom.dcmread(path, stop_before_pixels=True)

    assert "," in ds.InstitutionName

    series_action = SeriesAction(
        series_instance_uid=series_a.series_instance_uid,
        tags=[TagActionEntry(tag="0008,0080", keyword="InstitutionName", action=TagAction.REMOVE)],
    )
    erased, _, _ = apply_actions(ds, series_action)

    assert erased == 1
    assert "InstitutionName" not in ds


def test_blank_vs_remove_semantics():
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)
    ds = pydicom.dcmread(series_a.files[0], stop_before_pixels=True)

    series_action = SeriesAction(
        series_instance_uid=series_a.series_instance_uid,
        tags=[
            TagActionEntry(tag="0010,0020", keyword="PatientID", action=TagAction.BLANK),
            TagActionEntry(tag="0010,0010", keyword="PatientName", action=TagAction.REMOVE),
        ],
    )
    apply_actions(ds, series_action)

    assert "PatientID" in ds  # element stays present
    assert ds.PatientID == ""  # but empty
    assert "PatientName" not in ds  # element gone entirely


def test_per_instance_variance_erased_on_every_instance():
    """OperatorsName differs across the two instances in series B — the erasure must apply
    independently to each instance's own value, not get skipped because the series-level
    value was ambiguous (the original tool's per-instance-collapse bug)."""
    report = scan_directory(_fixtures())
    series_b = _series_by_modality_and_count(report, "US", 2)

    series_action = SeriesAction(
        series_instance_uid=series_b.series_instance_uid,
        tags=[TagActionEntry(tag="0008,1070", keyword="OperatorsName", action=TagAction.REMOVE)],
    )
    for path in series_b.files:
        ds = pydicom.dcmread(path, stop_before_pixels=True)
        erased, _, _ = apply_actions(ds, series_action)
        assert erased == 1
        assert "OperatorsName" not in ds


def test_remove_series_end_to_end_via_apply_cli(tmp_path):
    """apply must skip every file belonging to a remove_series series, matched by
    SeriesInstanceUID rather than by source path."""
    from dicom_scrub.cli import _cmd_apply
    import argparse

    report = scan_directory(_fixtures())
    series_c = _series_by_modality_and_count(report, "CT", 1)

    manifest = ActionsManifest(series=[SeriesAction(series_instance_uid=series_c.series_instance_uid, remove_series=True)])
    actions_path = tmp_path / "actions.yaml"
    from dicom_scrub.report import write_actions_yaml
    write_actions_yaml(manifest, str(actions_path))

    out_dir = tmp_path / "out"
    args = argparse.Namespace(
        source=_fixtures(),
        actions=str(actions_path),
        out=str(out_dir),
        remap_uids=False,
        verify=False,
        follow_symlinks=False,
    )
    exit_code = _cmd_apply(args)
    assert exit_code == 0

    remaining_files = [
        os.path.join(dp, f) for dp, _, fs in os.walk(out_dir) for f in fs
    ]
    assert len(remaining_files) == 5  # 6 source files minus series C's 1 file
    for path in remaining_files:
        ds = pydicom.dcmread(path, stop_before_pixels=True)
        assert str(ds.SeriesInstanceUID) != series_c.series_instance_uid


def test_verify_catches_a_deliberately_missed_erasure(tmp_path):
    """The direct regression test for the bug that motivated this tool: verify must flag a
    tag that was supposed to be erased but wasn't."""
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)

    manifest = ActionsManifest(
        series=[
            SeriesAction(
                series_instance_uid=series_a.series_instance_uid,
                tags=[
                    TagActionEntry(tag="0010,0010", keyword="PatientName", action=TagAction.REMOVE)
                ],
            )
        ]
    )

    # Simulate a scrubber bug: copy the file through untouched (erasure "didn't take").
    out_dir = tmp_path / "broken_out"
    out_dir.mkdir()
    src_path = series_a.files[0]
    ds = pydicom.dcmread(src_path)
    save_scrubbed(ds, str(out_dir / "untouched.dcm"))  # PatientName still present

    result = _verify_directory(str(out_dir), manifest)

    assert result.is_clean is False
    assert any(rf.tag == "0010,0010" for rf in result.residual_findings)


def test_verify_passes_when_erasure_actually_applied(tmp_path):
    report = scan_directory(_fixtures())
    series_a = _series_by_modality_and_count(report, "CT", 3)

    tags = [TagActionEntry(tag="0010,0010", keyword="PatientName", action=TagAction.REMOVE)]
    series_action = SeriesAction(series_instance_uid=series_a.series_instance_uid, tags=tags)
    manifest = ActionsManifest(series=[series_action])

    out_dir = tmp_path / "clean_out"
    out_dir.mkdir()
    ds = pydicom.dcmread(series_a.files[0])
    apply_actions(ds, series_action)
    save_scrubbed(ds, str(out_dir / "scrubbed.dcm"))

    result = _verify_directory(str(out_dir), manifest)
    assert result.is_clean is True
