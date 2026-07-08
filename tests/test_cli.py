"""End-to-end CLI tests: exit codes and the full scan -> edit -> apply -> verify pipeline.

Requires fixtures to be generated first:
    python fixtures/create_test_fixtures.py
"""

import argparse
import os

import pydicom
import pytest
import yaml

from dicom_scrub.cli import _cmd_apply, _cmd_scan, _cmd_verify
from dicom_scrub.scanner import walk_files

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures", "data")


def _fixtures():
    if not os.path.isdir(FIXTURES_DIR):
        pytest.skip("Fixtures not found (run fixtures/create_test_fixtures.py)")
    return FIXTURES_DIR


def _scan_args(directory, output):
    return argparse.Namespace(directory=directory, output=output, follow_symlinks=False)


def _apply_args(source, actions, out, remap_uids=False, verify=False):
    return argparse.Namespace(
        source=source, actions=actions, out=out, remap_uids=remap_uids, verify=verify,
        follow_symlinks=False,
    )


def _verify_args(directory, actions):
    return argparse.Namespace(directory=directory, actions=actions)


def test_scan_exit_code_1_when_phi_present(tmp_path):
    exit_code = _cmd_scan(_scan_args(_fixtures(), str(tmp_path / "report")))
    assert exit_code == 1


def test_scan_exit_code_0_on_clean_directory(tmp_path):
    empty_dicom_dir = tmp_path / "empty"
    empty_dicom_dir.mkdir()
    exit_code = _cmd_scan(_scan_args(str(empty_dicom_dir), str(tmp_path / "report")))
    assert exit_code == 0


def test_scan_not_a_directory_returns_2(tmp_path):
    exit_code = _cmd_scan(_scan_args(str(tmp_path / "nope"), str(tmp_path / "report")))
    assert exit_code == 2


def test_scan_writes_all_report_artifacts(tmp_path):
    out = tmp_path / "report"
    _cmd_scan(_scan_args(_fixtures(), str(out)))
    assert (out / "report.csv").is_file()
    assert (out / "report.jsonl").is_file()
    assert (out / "index.json").is_file()
    assert (out / "actions.yaml").is_file()


def test_full_pipeline_scan_edit_apply_verify(tmp_path):
    """The canonical end-to-end flow: scan, hand-edit the manifest, apply, and confirm via
    verify that every requested erasure actually took effect."""
    report_dir = tmp_path / "report"
    scan_exit = _cmd_scan(_scan_args(_fixtures(), str(report_dir)))
    assert scan_exit == 1

    actions_path = report_dir / "actions.yaml"
    with open(actions_path) as f:
        manifest = yaml.safe_load(f)

    removed_a_series = False
    for series in manifest["series"]:
        if series["file_count"] == 1 and not removed_a_series:
            series["remove_series"] = True
            removed_a_series = True
            continue
        for tag in series["tags"]:
            if tag["keyword"] in ("PatientName", "InstitutionName", "RequestedProcedureDescription"):
                tag["action"] = "remove"
            elif tag["keyword"] == "Unknown":
                tag["action"] = "remove"

    with open(actions_path, "w") as f:
        yaml.safe_dump(manifest, f, sort_keys=False)

    out_dir = tmp_path / "clean"
    apply_exit = _cmd_apply(
        _apply_args(_fixtures(), str(actions_path), str(out_dir), verify=True)
    )
    assert apply_exit == 0

    # The removed series' file must not exist anywhere in the output.
    output_files = list(walk_files(str(out_dir)))
    assert len(output_files) == 5  # 6 source files - 1 removed series' file

    for path in output_files:
        ds = pydicom.dcmread(path, stop_before_pixels=True)
        assert "PatientName" not in ds

    # Standalone verify against the already-produced output must also report clean.
    verify_exit = _cmd_verify(_verify_args(str(out_dir), str(actions_path)))
    assert verify_exit == 0


def test_apply_missing_source_returns_2(tmp_path):
    exit_code = _cmd_apply(
        _apply_args(str(tmp_path / "nope"), str(tmp_path / "actions.yaml"), str(tmp_path / "out"))
    )
    assert exit_code == 2


def test_apply_missing_actions_file_returns_2(tmp_path):
    exit_code = _cmd_apply(_apply_args(_fixtures(), str(tmp_path / "nope.yaml"), str(tmp_path / "out")))
    assert exit_code == 2


def test_verify_returns_2_when_residual_phi_found(tmp_path):
    """verify against an *untouched* copy of the source (simulating a scrubber that silently
    failed to erase anything) must fail loudly rather than report clean."""
    import shutil

    report_dir = tmp_path / "report"
    _cmd_scan(_scan_args(_fixtures(), str(report_dir)))

    broken_out = tmp_path / "broken"
    shutil.copytree(_fixtures(), broken_out)

    exit_code = _cmd_verify(_verify_args(str(broken_out), str(report_dir / "actions.yaml")))
    assert exit_code == 2
