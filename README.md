# dicom-scrub

Scan DICOM directories for PHI in metadata tags, review it, and produce de-identified copies.
Sibling project to [dicom-phi-scan](https://github.com/elijahrockers/dicom-phi-scan) — this tool
covers the header/tag layer plus scrubbing; it does not do pixel-level (burned-in) PHI detection.

## Installation

Requires Python 3.10+.

```bash
git clone <this-repo> dicom-scrub && cd dicom-scrub   # or just cd into it if you already have it
python3 -m venv .venv && source .venv/bin/activate    # optional but recommended
pip install -e .                                        # core install
pip install -e ".[dev]"                                  # + pytest/ruff, for running tests
```

Verify it installed:

```bash
dicom-scrub --help
```

## Usage

The workflow is three independently-runnable steps: **scan** a directory, **edit** the manifest
it produces, then **apply** it to write de-identified copies.

### Try it now on synthetic data

```bash
python fixtures/create_test_fixtures.py   # generates synthetic DICOMs under fixtures/data/
dicom-scrub scan --dir fixtures/data -o ./report
# edit ./report/actions.yaml (see step 2 below)
dicom-scrub apply --source fixtures/data --actions ./report/actions.yaml --out ./clean --verify
```

### 1. Scan

```bash
dicom-scrub scan --dir ./study -o ./report
```

Recursively walks `./study`, groups DICOM instances into series by `SeriesInstanceUID`, and
writes four files to `./report/`:

| File | Contents |
|------|----------|
| `report.csv` | One row per series, one column per PHI tag found — for a quick human scan |
| `report.jsonl` | One JSON object per series with full finding detail (incl. sequence position) |
| `index.json` | A lightweight `SeriesInstanceUID -> files` map, for reference |
| `actions.yaml` | An editable manifest, pre-populated with the PS3.15-recommended action for every tag found |

### 2. Edit the actions manifest

Open `./report/actions.yaml` and set each tag's `action`:

```yaml
- tag: "0010,0010"
  keyword: PatientName
  action: remove        # keep | blank | remove | replace | remap_uid
  replace_value: null
```

To drop an entire series from the output, set `remove_series: true` on that series' entry
instead of editing its tags.

### 3. Apply (and verify)

```bash
dicom-scrub apply --source ./study --actions ./report/actions.yaml --out ./clean --verify
```

Writes de-identified copies to `./clean/` — `./study` is never modified. `--verify` immediately
re-scans `./clean/` and confirms every requested erasure actually took effect.

Other useful forms:

```bash
# Also consistently remap UIDs (StudyInstanceUID, SeriesInstanceUID, SOPInstanceUID, ...)
dicom-scrub apply --source ./study --actions ./report/actions.yaml --out ./clean --remap-uids

# Verify a directory that was already scrubbed, standalone
dicom-scrub verify --dir ./clean --actions ./report/actions.yaml
```

## How It Works

- **`scan`** groups by `SeriesInstanceUID`, not folder layout, and recursively finds
  PHI-candidate elements — including tags nested inside Sequences, private (manufacturer) tags,
  and the file-meta header.
- **`actions.yaml`** is a structured, per-tag decision file, not a spreadsheet cell — one
  unambiguous action per tag per series.
- **`apply`** re-reads the source directory itself (never trusts a stale index), matches every
  file to its manifest entry by `SeriesInstanceUID`, and writes to a new output directory.
- **`verify`** can be run as part of `apply` or standalone against any already-scrubbed directory
  plus the `actions.yaml` that was applied to it, to confirm no residual PHI remains.

### Why the manifest is separate from the report

A prior version of this workflow used one CSV for both review and edits: rows were series,
columns were metadata elements, and cells with multiple distinct values were comma-joined. That
broke in several ways — commas inside values collided with the CSV delimiter, edits keyed by file
path drifted if files moved, and a tag's value varying across instances in a series made erasure
ambiguous. `dicom-scrub` splits these concerns: `report.csv`/`report.jsonl` are read-only review
artifacts; `actions.yaml` (structured YAML, one row per tag per series, matched by UID) is the
only thing `apply` consumes.

## CLI Reference

### Options

| Flag | Command | Description |
|------|---------|-------------|
| `--dir DIR` | scan, verify | Directory to scan / verify |
| `-o, --output DIR` | scan | Output directory for the report |
| `--source SRC` | apply | Source DICOM directory (never modified) |
| `--actions FILE` | apply, verify | Path to `actions.yaml` (or `.json`) |
| `--out DIR` | apply | Output directory for scrubbed copies |
| `--remap-uids` | apply | Enable `remap_uid` actions (off by default, even if requested in the manifest) |
| `--verify` | apply | Re-scan the output immediately after writing it |
| `-L` | scan, apply | Follow symbolic links |
| `-v` | all | Verbose logging |

### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Clean / success |
| 1 | PHI detected (`scan` only) |
| 2 | Errors occurred, or `verify` found residual PHI |

## Architecture

| Module | Purpose |
|--------|---------|
| `dicom_scrub/models.py` | Pydantic models for scan reports and the actions manifest |
| `dicom_scrub/deid_profile.py` | Curated PS3.15 confidentiality-profile tag table, keyed via pydicom's own data dictionary |
| `dicom_scrub/reader.py` | `extract_findings()` — recursive PHI walk (dataset + sequences + file-meta) |
| `dicom_scrub/scanner.py` | `scan_directory()` — walk, group by SeriesInstanceUID, aggregate |
| `dicom_scrub/scrubber.py` | `apply_actions()` — recursive eraser matching the same walk as `reader.py` |
| `dicom_scrub/report.py` | CSV/JSONL/index writers, `actions.yaml` (de)serialization |
| `dicom_scrub/cli.py` | argparse CLI: `scan` / `apply` / `verify` |

## Development

```bash
pytest           # Run tests
ruff check .     # Lint
```

All test and fixture data is synthetic — no real patient data is used.
