#!/usr/bin/env python3
"""Generate synthetic DICOM fixtures for dicom-scrub tests.

All data here is synthetic — no real patient data is ever used. The fixtures are built to
exercise each bug class the original CSV-round-trip scrubber suffered from:

  - CT_SeriesA: an InstitutionName value containing a comma (CSV-collision regression) and a
    PHI value nested inside a Sequence (unreachable-tag regression).
  - US_SeriesB: OperatorsName differs per instance within the same series (per-instance-variance
    regression), plus a private tag carrying PHI (unreachable-tag regression).
  - CT_SeriesC: a minimal single-instance series, used as the "remove this whole series" case.

Run: python fixtures/create_test_fixtures.py
"""

import os
import shutil

from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, UltrasoundImageStorage, generate_uid

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "data")


def _new_dataset(sop_class_uid: str, sop_instance_uid: str) -> FileDataset:
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = sop_class_uid
    file_meta.MediaStorageSOPInstanceUID = sop_instance_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = sop_class_uid
    ds.SOPInstanceUID = sop_instance_uid
    ds.is_little_endian = True
    ds.is_implicit_VR = False
    return ds


def _write(ds: FileDataset, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ds.save_as(path, enforce_file_format=True)


def build_series_a() -> None:
    """CT, 3 instances: comma-containing value + sequence-nested PHI."""
    study_uid = generate_uid()
    series_uid = generate_uid()

    for i in range(1, 4):
        sop_uid = generate_uid()
        ds = _new_dataset(CTImageStorage, sop_uid)
        ds.Modality = "CT"
        ds.PatientName = "Doe^John"
        ds.PatientID = "MRN-0001"
        ds.PatientBirthDate = "19800101"
        ds.StudyInstanceUID = study_uid
        ds.SeriesInstanceUID = series_uid
        ds.StudyID = "STU001"
        ds.AccessionNumber = "ACC001"
        ds.StudyDate = "20240115"
        ds.ReferringPhysicianName = "Smith^Jane"
        # Comma-containing value: this is exactly what breaks a hand-joined CSV cell.
        ds.InstitutionName = "St. Mary's Hospital, Springfield"

        # PHI nested inside a sequence — invisible to a flat top-level tag scan.
        req_item = Dataset()
        req_item.RequestedProcedureDescription = "Requested by Dr. Alice Requester"
        req_item.RequestedProcedureID = "REQ-001"
        ds.RequestAttributesSequence = Sequence([req_item])

        ds.Rows = 2
        ds.Columns = 2
        ds.BitsAllocated = 8
        ds.PixelRepresentation = 0
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"

        _write(ds, os.path.join(FIXTURES_DIR, "patient1", "CT", f"IM{i:03d}.dcm"))


def build_series_b() -> None:
    """US, 2 instances: OperatorsName varies per instance + a private-tag PHI value."""
    study_uid = generate_uid()
    series_uid = generate_uid()
    operator_names = ["Tech^Alice", "Tech^Bob"]

    for i, operator in enumerate(operator_names, start=1):
        sop_uid = generate_uid()
        ds = _new_dataset(UltrasoundImageStorage, sop_uid)
        ds.Modality = "US"
        ds.PatientName = "Roe^Jane"
        ds.PatientID = "MRN-0002"
        ds.PatientBirthDate = "19750606"
        ds.StudyInstanceUID = study_uid
        ds.SeriesInstanceUID = series_uid
        ds.StudyID = "STU002"
        ds.AccessionNumber = "ACC002"
        ds.StudyDate = "20240203"
        ds.OperatorsName = operator  # differs across instances of this series

        # Private tag carrying PHI: group 0x0009 is odd -> private, invisible to the standard
        # data dictionary. Manufacturers routinely stash identifying info here.
        block_creator_tag = Tag(0x0009, 0x0010)
        ds.add_new(block_creator_tag, "LO", "ACME PRIVATE BLOCK")
        private_data_tag = Tag(0x0009, 0x1001)
        ds.add_new(private_data_tag, "LO", "PrivateNote^Contains^PatientData")

        ds.Rows = 2
        ds.Columns = 2
        ds.BitsAllocated = 8
        ds.PixelRepresentation = 0
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"

        _write(ds, os.path.join(FIXTURES_DIR, "patient2", "US", f"IM{i:03d}.dcm"))


def build_series_c() -> None:
    """CT, 1 instance: minimal series used as the 'remove this whole series' fixture."""
    study_uid = generate_uid()
    series_uid = generate_uid()
    sop_uid = generate_uid()

    ds = _new_dataset(CTImageStorage, sop_uid)
    ds.Modality = "CT"
    ds.PatientName = "Poe^Edgar"
    ds.PatientID = "MRN-0003"
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.StudyID = "STU003"
    ds.AccessionNumber = "ACC003"
    ds.StudyDate = "20240310"

    ds.Rows = 2
    ds.Columns = 2
    ds.BitsAllocated = 8
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"

    _write(ds, os.path.join(FIXTURES_DIR, "patient3", "CT_secondary", "IM001.dcm"))


def main() -> None:
    if os.path.isdir(FIXTURES_DIR):
        shutil.rmtree(FIXTURES_DIR)
    build_series_a()
    build_series_b()
    build_series_c()
    print(f"Wrote synthetic DICOM fixtures to {FIXTURES_DIR}")


if __name__ == "__main__":
    main()
