"""Round-trip serialization tests for the report and actions-manifest models."""

from dicom_scrub.models import (
    ActionsManifest,
    ApplyResult,
    FileError,
    ScanReport,
    SeriesAction,
    SeriesRecord,
    TagAction,
    TagActionEntry,
    TagFinding,
    TagValue,
    VerifyResult,
)


def _sample_finding() -> TagFinding:
    return TagFinding(
        tag="0010,0010",
        keyword="PatientName",
        vr="PN",
        is_private=False,
        in_sequence_path=None,
        values=[TagValue(value="Doe^John", instance_count=3)],
    )


def test_scan_report_round_trip():
    record = SeriesRecord(
        series_instance_uid="1.2.3",
        study_instance_uid="1.2.4",
        sop_class_uid="1.2.840.10008.5.1.4.1.1.2",
        modality="CT",
        patient_id="MRN-1",
        files=["/a/1.dcm", "/a/2.dcm"],
        findings=[_sample_finding()],
    )
    report = ScanReport(
        source_dir="/a",
        series=[record],
        errors=[FileError(filepath="/a/bad.dcm", error="corrupt")],
    )

    dumped = report.model_dump_json()
    restored = ScanReport.model_validate_json(dumped)

    assert restored.total_series == 1
    assert restored.total_files == 2
    assert restored.total_findings == 1
    assert restored.series[0].findings[0].values[0].value == "Doe^John"
    assert restored.errors[0].error == "corrupt"


def test_series_record_has_variance():
    finding_stable = _sample_finding()
    finding_variable = TagFinding(
        tag="0008,1070",
        keyword="OperatorsName",
        vr="PN",
        values=[
            TagValue(value="Tech^Alice", instance_count=1),
            TagValue(value="Tech^Bob", instance_count=1),
        ],
    )
    assert finding_stable.has_variance is False
    assert finding_variable.has_variance is True


def test_actions_manifest_round_trip_yaml_safe_types():
    manifest = ActionsManifest(
        remap_uids=True,
        series=[
            SeriesAction(
                series_instance_uid="1.2.3",
                modality="CT",
                file_count=2,
                remove_series=False,
                tags=[
                    TagActionEntry(tag="0010,0010", keyword="PatientName", action=TagAction.REMOVE),
                    TagActionEntry(
                        tag="0008,0050",
                        keyword="AccessionNumber",
                        action=TagAction.REPLACE,
                        replace_value="ANON-1",
                    ),
                ],
            )
        ],
    )

    # model_dump(mode="json") is what report.write_actions_yaml feeds to yaml.safe_dump —
    # every value must be a plain YAML-safe type (str/bool/int/None/list/dict), not an Enum.
    dumped = manifest.model_dump(mode="json")
    assert dumped["series"][0]["tags"][0]["action"] == "remove"
    assert isinstance(dumped["remap_uids"], bool)

    restored = ActionsManifest.model_validate(dumped)
    assert restored.action_for_series("1.2.3").action_for("0010,0010").action == TagAction.REMOVE


def test_actions_manifest_lookup_miss_returns_none():
    manifest = ActionsManifest(series=[])
    assert manifest.action_for_series("nonexistent") is None


def test_series_action_action_for_miss_returns_none():
    series_action = SeriesAction(series_instance_uid="1.2.3")
    assert series_action.action_for("0010,0010") is None


def test_apply_result_counts_written_and_skipped():
    from dicom_scrub.models import ApplyFileResult

    result = ApplyResult(
        source_dir="/src",
        output_dir="/out",
        files=[
            ApplyFileResult(
                source_path="/src/a.dcm",
                output_path="/out/a.dcm",
                series_instance_uid="1.2.3",
                tags_erased=2,
                tags_replaced=0,
                tags_remapped=0,
            ),
            ApplyFileResult(
                source_path="/src/b.dcm",
                output_path=None,
                series_instance_uid="1.2.4",
                tags_erased=0,
                tags_replaced=0,
                tags_remapped=0,
            ),
        ],
    )
    assert result.files_written == 1
    assert result.files_skipped == 1


def test_verify_result_is_clean():
    clean = VerifyResult(checked_dir="/out", files_checked=2)
    assert clean.is_clean is True

    dirty = VerifyResult(
        checked_dir="/out",
        files_checked=2,
        errors=[FileError(filepath="/out/a.dcm", error="oops")],
    )
    assert dirty.is_clean is False
