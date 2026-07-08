# CLAUDE.md — dicom-scrub

## Overview

Scans DICOM directories for PHI in metadata (header/tag) elements and produces de-identified
copies. Sibling project to `dicom-phi-scan`, `png-phi-scan`, `avi-phi-scan`, `nifti-phi-scan`.
Unlike the pixel-OCR siblings, this operates purely on DICOM tags — no OCR, no image content
scanning.

## Quick Start

```bash
pip install -e .
python fixtures/create_test_fixtures.py             # Generate synthetic test DICOMs
dicom-scrub scan --dir ./study -o ./report           # Scan -> report.csv/jsonl + actions.yaml
dicom-scrub apply --source ./study --actions ./report/actions.yaml --out ./clean --verify
pytest                                                # Unit tests
ruff check .                                          # Lint
```

## Architecture

- `dicom_scrub/models.py` — Pydantic models. Two families kept deliberately separate: report
  models (`TagFinding`, `SeriesRecord`, `ScanReport`) describe what was found; actions models
  (`TagActionEntry`, `SeriesAction`, `ActionsManifest`) describe what to do about it. `apply`
  only ever consumes the second family.
- `dicom_scrub/deid_profile.py` — curated PS3.15 confidentiality-profile tag table. Tags are
  resolved by keyword through `pydicom.datadict.tag_for_keyword`, never hand-transcribed hex, so
  the table can't drift from pydicom's own dictionary. `is_phi_tag()` also flags any private
  (odd-group) tag.
- `dicom_scrub/reader.py` — `extract_findings(ds)`: recursively walks a dataset's file-meta
  header, top-level elements, and every nested Sequence. This is what makes PHI in
  `RequestAttributesSequence`-style nested structures and private tags visible at all.
- `dicom_scrub/scanner.py` — `scan_directory()` walks the source tree, groups instances by
  `SeriesInstanceUID` (not folder path), and aggregates per-tag distinct values with
  per-value instance counts (`TagValue.instance_count`) so per-instance variance is visible
  rather than silently collapsed. `build_actions_template()` dedupes a tag across multiple
  sequence positions into one manifest row — one action decision per tag per series, always.
- `dicom_scrub/scrubber.py` — `apply_actions(ds, series_action)` walks the same
  file-meta+dataset+sequence structure as `reader.py` and applies each tag's action wherever
  that tag occurs. `remap_uids` is a manifest/CLI-wide toggle; a `remap_uid` action is a no-op
  unless it's explicitly on.
- `dicom_scrub/report.py` — `report.csv` (wide, one column per tag, via `csv.writer` — never
  hand-joined strings) + `report.jsonl` (full detail) + `index.json` (informational only,
  `apply` never depends on it) + `actions.yaml` read/write.
- `dicom_scrub/cli.py` — argparse `scan` / `apply` / `verify` subcommands.

## Design Rationale — why report and actions are separate files

The prior scrub workflow used one CSV for both review and edits (rows = series, columns = tags,
multi-value cells comma-joined). It broke: commas inside values collided with the CSV delimiter,
edits keyed by path drifted when files moved, and per-instance value variance within a series
made erasure ambiguous — some tags marked for erasure silently weren't touched. `dicom-scrub`
fixes this structurally:

- `report.csv`/`report.jsonl` are **read-only**, never parsed back in.
- `actions.yaml` is the **only** apply input — keyed by `SeriesInstanceUID` and tag, one
  unambiguous action per tag per series.
- `apply` always re-derives series membership by reading `SeriesInstanceUID` directly off each
  source file at apply time — never from a possibly-stale index.
- `verify` re-scans the output and fails loudly (exit 2) if any requested erasure didn't take —
  this is the direct fix for "some elements designated for erasure were not affected."

## CLI Exit Codes

- 0: clean / success
- 1: PHI detected (`scan` only)
- 2: errors, or `verify` found residual PHI

## Conventions

- Python 3.10+, ruff (line-length=100), pytest
- All test/fixture data is synthetic — never use real patient data
- pydicom for all DICOM I/O; tag identity always via `pydicom`'s data dictionary, never
  hand-typed hex where a keyword lookup is possible
