"""CLI entry point: `dicom-scrub scan|apply|verify`."""

import argparse
import logging
import os
import sys
import time

from .models import ActionsManifest, ApplyFileResult, ApplyResult, FileError, ResidualFinding
from .models import SeriesAction, TagAction, VerifyResult
from .reader import extract_findings
from .report import read_actions_manifest, write_actions_yaml, write_csv, write_index, write_jsonl
from .scanner import build_actions_template, read_dicom, scan_directory, walk_files
from .scrubber import apply_actions, save_scrubbed

logger = logging.getLogger(__name__)


# --- scan ----------------------------------------------------------------------------------


def _cmd_scan(args: argparse.Namespace) -> int:
    if not os.path.isdir(args.directory):
        print(f"Not a directory: {args.directory}", file=sys.stderr)
        return 2

    t0 = time.monotonic()
    print(f"Scanning {args.directory} ...")
    report = scan_directory(args.directory, follow_symlinks=args.follow_symlinks)
    print(
        f"Scanned {report.total_files} files in {report.total_series} series"
        f" ({time.monotonic() - t0:.1f}s)"
    )

    os.makedirs(args.output, exist_ok=True)
    csv_path = os.path.join(args.output, "report.csv")
    jsonl_path = os.path.join(args.output, "report.jsonl")
    index_path = os.path.join(args.output, "index.json")
    actions_path = os.path.join(args.output, "actions.yaml")

    write_csv(report, csv_path)
    write_jsonl(report, jsonl_path)
    write_index(report, index_path)
    manifest = build_actions_template(report)
    write_actions_yaml(manifest, actions_path)

    print(f"\n{'=' * 60}")
    print("Scan Summary")
    print(f"{'=' * 60}")
    print(f"Series:          {report.total_series}")
    print(f"Files:           {report.total_files}")
    print(f"PHI-candidate findings: {report.total_findings}")
    print(f"Errors:          {len(report.errors)}")
    print()
    print(f"Report (wide CSV):    {csv_path}")
    print(f"Report (JSONL):       {jsonl_path}")
    print(f"Series index:         {index_path}")
    print(f"Actions manifest:     {actions_path}")
    print(
        "\nEdit actions.yaml, then run:\n"
        f"  dicom-scrub apply --source {args.directory} --actions {actions_path} --out OUTDIR"
    )
    print(f"{'=' * 60}\n")

    for err in report.errors:
        print(f"  ERROR {err.filepath}: {err.error}", file=sys.stderr)

    if report.errors:
        return 2
    return 1 if report.total_findings > 0 else 0


# --- apply -----------------------------------------------------------------------------------


def _cmd_apply(args: argparse.Namespace) -> int:
    if not os.path.isdir(args.source):
        print(f"Not a directory: {args.source}", file=sys.stderr)
        return 2
    if not os.path.isfile(args.actions):
        print(f"Actions manifest not found: {args.actions}", file=sys.stderr)
        return 2

    manifest: ActionsManifest = read_actions_manifest(args.actions)
    remap_uids = args.remap_uids or manifest.remap_uids
    removed_uids = {s.series_instance_uid for s in manifest.series if s.remove_series}

    source_root = os.path.realpath(args.source)
    out_root = os.path.realpath(args.out)
    os.makedirs(out_root, exist_ok=True)

    uid_map: dict[str, str] = {}
    result = ApplyResult(source_dir=source_root, output_dir=out_root)

    t0 = time.monotonic()
    n_seen = 0
    for path in walk_files(source_root, follow_symlinks=args.follow_symlinks):
        try:
            ds = read_dicom(path)
        except Exception as exc:  # noqa: BLE001
            result.errors.append(FileError(filepath=path, error=str(exc)))
            continue
        if ds is None:
            continue  # not a DICOM file

        n_seen += 1
        series_uid = str(getattr(ds, "SeriesInstanceUID", "") or "")
        if not series_uid:
            result.errors.append(
                FileError(filepath=path, error="Missing SeriesInstanceUID; cannot apply actions")
            )
            continue

        rel_path = os.path.relpath(path, source_root)
        out_path = os.path.join(out_root, rel_path)

        if series_uid in removed_uids:
            result.files.append(
                ApplyFileResult(
                    source_path=path,
                    output_path=None,
                    series_instance_uid=series_uid,
                    tags_erased=0,
                    tags_replaced=0,
                    tags_remapped=0,
                )
            )
            continue

        series_action = manifest.action_for_series(series_uid) or SeriesAction(
            series_instance_uid=series_uid
        )
        try:
            erased, replaced, remapped = apply_actions(
                ds, series_action, remap_uids=remap_uids, uid_map=uid_map
            )
            save_scrubbed(ds, out_path)
        except Exception as exc:  # noqa: BLE001
            result.errors.append(FileError(filepath=path, error=str(exc)))
            continue

        result.files.append(
            ApplyFileResult(
                source_path=path,
                output_path=out_path,
                series_instance_uid=series_uid,
                tags_erased=erased,
                tags_replaced=replaced,
                tags_remapped=remapped,
            )
        )

    result.series_removed = sorted(removed_uids)

    print(
        f"Processed {n_seen} DICOM files in {time.monotonic() - t0:.1f}s: "
        f"{result.files_written} written, {result.files_skipped} skipped (removed series)"
    )
    print(f"{'=' * 60}")
    print("Apply Summary")
    print(f"{'=' * 60}")
    print(f"Files written:   {result.files_written}")
    print(f"Files skipped:   {result.files_skipped} (series marked remove_series)")
    print(f"Series removed:  {len(result.series_removed)}")
    total_erased = sum(f.tags_erased for f in result.files)
    total_replaced = sum(f.tags_replaced for f in result.files)
    total_remapped = sum(f.tags_remapped for f in result.files)
    print(f"Tags erased:     {total_erased}")
    print(f"Tags replaced:   {total_replaced}")
    print(f"UIDs remapped:   {total_remapped}" + ("" if remap_uids else " (remap_uids is off)"))
    print(f"Errors:          {len(result.errors)}")
    print(f"{'=' * 60}\n")

    for err in result.errors:
        print(f"  ERROR {err.filepath}: {err.error}", file=sys.stderr)

    exit_code = 2 if result.errors else 0

    if args.verify:
        print("Verifying output ...")
        vresult = _verify_directory(out_root, manifest)
        _print_verify_result(vresult)
        if vresult.residual_findings or vresult.errors:
            exit_code = 2

    return exit_code


# --- verify ------------------------------------------------------------------------------------


def _verify_directory(directory: str, manifest: ActionsManifest) -> VerifyResult:
    """Re-scan `directory` and confirm every REMOVE/BLANK action actually took effect, and every
    `remove_series` series has no files present. This is the direct check for the bug class this
    tool was built to catch: an erasure silently not applied."""
    result = VerifyResult(checked_dir=directory, files_checked=0)
    found_series_uids: set[str] = set()

    removed_uids = {s.series_instance_uid for s in manifest.series if s.remove_series}

    for path in walk_files(directory):
        try:
            ds = read_dicom(path)
        except Exception as exc:  # noqa: BLE001
            result.errors.append(FileError(filepath=path, error=str(exc)))
            continue
        if ds is None:
            continue

        result.files_checked += 1
        series_uid = str(getattr(ds, "SeriesInstanceUID", "") or "")
        found_series_uids.add(series_uid)

        series_action = manifest.action_for_series(series_uid)
        if series_action is None:
            continue  # not covered by the manifest; nothing to verify

        findings_by_tag: dict[str, list[str]] = {}
        for found in extract_findings(ds):
            tag_hex = f"{found.tag.group:04X},{found.tag.element:04X}"
            findings_by_tag.setdefault(tag_hex, []).append(found.value_str)

        for entry in series_action.tags:
            if entry.action == TagAction.REMOVE:
                if entry.tag in findings_by_tag:
                    for value in findings_by_tag[entry.tag]:
                        result.residual_findings.append(
                            ResidualFinding(
                                filepath=path,
                                series_instance_uid=series_uid,
                                tag=entry.tag,
                                keyword=entry.keyword,
                                expected_action=TagAction.REMOVE,
                                residual_value=value,
                            )
                        )
            elif entry.action == TagAction.BLANK:
                for value in findings_by_tag.get(entry.tag, []):
                    if value != "":
                        result.residual_findings.append(
                            ResidualFinding(
                                filepath=path,
                                series_instance_uid=series_uid,
                                tag=entry.tag,
                                keyword=entry.keyword,
                                expected_action=TagAction.BLANK,
                                residual_value=value,
                            )
                        )

    for series_uid in sorted(removed_uids & found_series_uids):
        result.residual_findings.append(
            ResidualFinding(
                filepath=directory,
                series_instance_uid=series_uid,
                tag="(entire series)",
                keyword="remove_series",
                expected_action=TagAction.REMOVE,
                residual_value="series marked remove_series but files are still present",
            )
        )

    return result


def _print_verify_result(result: VerifyResult) -> None:
    print(f"{'=' * 60}")
    print("Verify Summary")
    print(f"{'=' * 60}")
    print(f"Files checked:      {result.files_checked}")
    print(f"Residual findings:  {len(result.residual_findings)}")
    print(f"Errors:             {len(result.errors)}")
    if result.residual_findings:
        print("\nResidual PHI (erasure did not take effect):")
        for rf in result.residual_findings:
            print(
                f"  [{rf.expected_action.value}] {rf.keyword} ({rf.tag}) in {rf.filepath}"
                f" -- still \"{rf.residual_value}\""
            )
    print(f"{'=' * 60}\n")


def _cmd_verify(args: argparse.Namespace) -> int:
    if not os.path.isdir(args.directory):
        print(f"Not a directory: {args.directory}", file=sys.stderr)
        return 2
    if not os.path.isfile(args.actions):
        print(f"Actions manifest not found: {args.actions}", file=sys.stderr)
        return 2

    manifest = read_actions_manifest(args.actions)
    result = _verify_directory(args.directory, manifest)
    _print_verify_result(result)

    if result.errors:
        return 2
    if result.residual_findings:
        return 2
    return 0


# --- argparse wiring -----------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scan DICOM directories for PHI metadata and produce de-identified copies",
        epilog=(
            "examples:\n"
            "  dicom-scrub scan --dir ./study -o ./report\n"
            "  dicom-scrub apply --source ./study --actions ./report/actions.yaml --out ./clean\n"
            "  dicom-scrub verify --dir ./clean --actions ./report/actions.yaml\n"
            "\n"
            "exit codes:\n"
            "  0  clean / success\n"
            "  1  PHI detected (scan only)\n"
            "  2  errors, or verify found residual PHI\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Recursively scan a directory for PHI metadata")
    p_scan.add_argument("--dir", dest="directory", required=True, help="Directory to scan")
    p_scan.add_argument("-o", "--output", required=True, help="Output directory for the report")
    p_scan.add_argument("-L", "--follow-symlinks", action="store_true")
    p_scan.set_defaults(func=_cmd_scan)

    p_apply = sub.add_parser("apply", help="Apply an actions manifest, writing de-identified copies")
    p_apply.add_argument("--source", required=True, help="Source DICOM directory (untouched)")
    p_apply.add_argument("--actions", required=True, help="Path to actions.yaml (or .json)")
    p_apply.add_argument("--out", required=True, help="Output directory for scrubbed copies")
    p_apply.add_argument(
        "--remap-uids", action="store_true",
        help="Enable remap_uid actions (off by default even if the manifest requests them)",
    )
    p_apply.add_argument(
        "--verify", action="store_true", help="Re-scan the output and confirm erasures took effect"
    )
    p_apply.add_argument("-L", "--follow-symlinks", action="store_true")
    p_apply.set_defaults(func=_cmd_apply)

    p_verify = sub.add_parser("verify", help="Confirm an actions manifest's erasures took effect")
    p_verify.add_argument("--dir", dest="directory", required=True, help="Directory to verify")
    p_verify.add_argument("--actions", required=True, help="Path to actions.yaml (or .json)")
    p_verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
