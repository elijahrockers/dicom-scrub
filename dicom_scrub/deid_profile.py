"""DICOM PS3.15 Basic Application Level Confidentiality Profile — curated tag table.

This is the single source of truth for what `scan` flags as PHI-candidate and what action
`actions.yaml` defaults to. Tags are looked up by **keyword** through pydicom's own data
dictionary (`pydicom.datadict.tag_for_keyword`) rather than hand-transcribed hex codes, so the
table can't silently drift from the standard dictionary pydicom ships.

Action codes follow PS3.15 Table E.1-1 (mapped onto our `TagAction` enum):
    D (replace with a non-identifying dummy) -> REPLACE
    Z (replace with zero-length / empty)      -> BLANK
    X (remove entirely)                       -> REMOVE
    U (replace UID, consistently per session) -> REMAP_UID
    K (keep — not identifying on its own)     -> KEEP

This table is a curated subset covering the tags most likely to carry PHI in routine CT/US/etc.
studies. It is not a verbatim reproduction of the full PS3.15 Annex E table.
"""

from dataclasses import dataclass

from pydicom.datadict import tag_for_keyword
from pydicom.tag import Tag

from .models import TagAction

# (keyword, action) — keyword must exist in pydicom's standard data dictionary.
_PROFILE_ENTRIES: list[tuple[str, TagAction]] = [
    # --- Patient identity ---
    ("PatientName", TagAction.BLANK),
    ("PatientID", TagAction.BLANK),
    ("IssuerOfPatientID", TagAction.REMOVE),
    ("PatientBirthDate", TagAction.BLANK),
    ("PatientBirthTime", TagAction.REMOVE),
    ("PatientSex", TagAction.KEEP),
    ("OtherPatientIDs", TagAction.REMOVE),
    ("OtherPatientNames", TagAction.REMOVE),
    ("OtherPatientIDsSequence", TagAction.REMOVE),
    ("PatientBirthName", TagAction.REMOVE),
    ("PatientAddress", TagAction.REMOVE),
    ("PatientMotherBirthName", TagAction.REMOVE),
    ("MilitaryRank", TagAction.REMOVE),
    ("BranchOfService", TagAction.REMOVE),
    ("MedicalRecordLocator", TagAction.REMOVE),
    ("EthnicGroup", TagAction.REMOVE),
    ("Occupation", TagAction.REMOVE),
    ("AdditionalPatientHistory", TagAction.REMOVE),
    ("PatientComments", TagAction.REMOVE),
    ("PatientAge", TagAction.KEEP),
    ("PatientWeight", TagAction.KEEP),
    ("PatientSize", TagAction.KEEP),
    ("ConfidentialityConstraintOnPatientDataDescription", TagAction.REMOVE),
    ("CurrentPatientLocation", TagAction.REMOVE),
    ("PatientInstitutionResidence", TagAction.REMOVE),
    ("PatientTelephoneNumbers", TagAction.REMOVE),
    ("ReferencedPatientSequence", TagAction.REMOVE),
    ("ResponsiblePerson", TagAction.REMOVE),
    ("ResponsibleOrganization", TagAction.REMOVE),
    # --- Physicians / operators / staff ---
    ("ReferringPhysicianName", TagAction.BLANK),
    ("ReferringPhysicianAddress", TagAction.REMOVE),
    ("ReferringPhysicianTelephoneNumbers", TagAction.REMOVE),
    ("PhysiciansOfRecord", TagAction.REMOVE),
    ("PerformingPhysicianName", TagAction.REMOVE),
    ("NameOfPhysiciansReadingStudy", TagAction.REMOVE),
    ("OperatorsName", TagAction.REMOVE),
    ("RequestingPhysician", TagAction.REMOVE),
    ("ScheduledPerformingPhysicianName", TagAction.REMOVE),
    ("PerformingPhysicianIdentificationSequence", TagAction.REMOVE),
    ("OperatorIdentificationSequence", TagAction.REMOVE),
    # --- Institution / device / site ---
    ("InstitutionName", TagAction.REMOVE),
    ("InstitutionAddress", TagAction.REMOVE),
    ("InstitutionalDepartmentName", TagAction.REMOVE),
    ("StationName", TagAction.REMOVE),
    ("DeviceSerialNumber", TagAction.REMOVE),
    ("PerformedStationName", TagAction.REMOVE),
    ("PerformedStationAETitle", TagAction.REMOVE),
    ("ProtocolName", TagAction.REMOVE),
    # --- Identifiers ---
    ("AccessionNumber", TagAction.BLANK),
    ("StudyID", TagAction.BLANK),
    ("PerformedProcedureStepID", TagAction.REMOVE),
    ("RequestAttributesSequence", TagAction.REMOVE),
    ("RequestedProcedureDescription", TagAction.REMOVE),
    ("RequestedProcedureID", TagAction.REMOVE),
    # --- Dates / times ---
    ("StudyDate", TagAction.BLANK),
    ("StudyTime", TagAction.BLANK),
    ("SeriesDate", TagAction.REMOVE),
    ("SeriesTime", TagAction.REMOVE),
    ("AcquisitionDate", TagAction.REMOVE),
    ("AcquisitionTime", TagAction.REMOVE),
    ("AcquisitionDateTime", TagAction.REMOVE),
    ("ContentDate", TagAction.REMOVE),
    ("ContentTime", TagAction.REMOVE),
    ("InstanceCreationDate", TagAction.REMOVE),
    ("InstanceCreationTime", TagAction.REMOVE),
    ("AdmittingDate", TagAction.REMOVE),
    ("AdmittingTime", TagAction.REMOVE),
    ("PerformedProcedureStepStartDate", TagAction.REMOVE),
    ("PerformedProcedureStepStartTime", TagAction.REMOVE),
    # --- Free-text / comments ---
    ("ImageComments", TagAction.REMOVE),
    ("DerivationDescription", TagAction.REMOVE),
    ("AdmittingDiagnosesDescription", TagAction.REMOVE),
    # --- UIDs (remapped for referential consistency, not simply stripped) ---
    ("StudyInstanceUID", TagAction.REMAP_UID),
    ("SeriesInstanceUID", TagAction.REMAP_UID),
    ("SOPInstanceUID", TagAction.REMAP_UID),
    ("FrameOfReferenceUID", TagAction.REMAP_UID),
]


@dataclass(frozen=True)
class ProfileEntry:
    keyword: str
    tag: Tag
    action: TagAction


def _build_profile() -> dict[Tag, ProfileEntry]:
    profile: dict[Tag, ProfileEntry] = {}
    for keyword, action in _PROFILE_ENTRIES:
        tag_int = tag_for_keyword(keyword)
        if tag_int is None:
            # Should never happen for standard keywords; skip rather than crash the whole table.
            continue
        tag = Tag(tag_int)
        profile[tag] = ProfileEntry(keyword=keyword, tag=tag, action=action)
    return profile


PROFILE: dict[Tag, ProfileEntry] = _build_profile()


def is_phi_tag(tag: Tag) -> bool:
    """True if `tag` is in the curated PS3.15 profile, or is a private tag.

    Private tags are heuristically treated as PHI-candidates: manufacturers routinely embed
    identifying info (patient/operator names, MRNs) in private blocks, and there's no standard
    dictionary to check them against.
    """
    return tag in PROFILE or tag.is_private


def recommended_action(tag: Tag) -> TagAction:
    """The default action for a tag: profile lookup, else REMOVE for private tags, else KEEP."""
    entry = PROFILE.get(tag)
    if entry is not None:
        return entry.action
    if tag.is_private:
        return TagAction.REMOVE
    return TagAction.KEEP


def keyword_for(tag: Tag) -> str:
    entry = PROFILE.get(tag)
    if entry is not None:
        return entry.keyword
    return "Unknown" if tag.is_private else ""
