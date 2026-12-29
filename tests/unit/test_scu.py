from contextlib import contextmanager
from types import SimpleNamespace

from pydicom import Dataset
from pydicom.multival import MultiValue
from pydicom.uid import UID
from pynetdicom import AE

from dimsechord._models import (
    AssociationConfig,
    ImageQuery,
    QueryRetrieveLevel,
    RetrieveRequest,
    SeriesQuery,
    StorageConfig,
    StorageMode,
    StudyQuery,
)
from dimsechord._scu import DicomOperations, _ds_float, _ds_str_list


def _ds(**kw) -> Dataset:
    ds = Dataset()
    for k, v in kw.items():
        setattr(ds, k, v)
    return ds


# ── _ds_float ────────────────────────────────────────────────────
def test_ds_float_numeric() -> None:
    assert _ds_float(_ds(SliceThickness="2.5"), "SliceThickness") == 2.5


def test_ds_float_drops_trailing_zero_precision() -> None:
    # Documents the accepted lossy conversion: DS wire text "2.500000" is
    # not preserved byte-for-byte, only its numeric value (DICOM JSON
    # represents DS as a JSON number, not a decimal string).
    assert _ds_float(_ds(SliceThickness="2.500000"), "SliceThickness") == 2.5


def test_ds_float_missing_returns_none() -> None:
    assert _ds_float(Dataset(), "SliceThickness") is None


def test_ds_float_empty_returns_none() -> None:
    assert _ds_float(_ds(SliceThickness=""), "SliceThickness") is None


def test_ds_float_non_numeric_returns_none(caplog) -> None:
    import logging

    # _ds_float is VR-agnostic (getattr + float). pydicom validates DS on
    # assignment, so we cannot seed a non-numeric SliceThickness directly;
    # use a non-DS attribute holding a non-numeric string to exercise the
    # same defensive branch a malformed DS would hit when decoded off-wire.
    with caplog.at_level(logging.WARNING):
        assert _ds_float(_ds(PatientID="not-a-number"), "PatientID") is None
    assert "PatientID" in caplog.text


# ── _ds_str_list ─────────────────────────────────────────────────
def test_ds_str_list_multivalue() -> None:
    ds = _ds(SOPClassesInStudy=MultiValue(UID, ["1.2.3", "1.2.4"]))
    assert _ds_str_list(ds, "SOPClassesInStudy") == ["1.2.3", "1.2.4"]


def test_ds_str_list_single_string() -> None:
    assert _ds_str_list(_ds(ImageType="ORIGINAL"), "ImageType") == ["ORIGINAL"]


def test_ds_str_list_missing_returns_none() -> None:
    assert _ds_str_list(Dataset(), "ImageType") is None


def test_ds_str_list_empty_returns_none() -> None:
    assert _ds_str_list(_ds(ImageType=""), "ImageType") is None


def test_ds_str_list_scalar_person_name() -> None:
    # OperatorsName (PN, VM 1-n): a single value comes back from pydicom as a
    # PersonName, not a str subclass. Naive iteration walks it
    # character-by-character — this guards against that regression.
    assert _ds_str_list(_ds(OperatorsName="OPER^X"), "OperatorsName") == ["OPER^X"]


# ── query builders request the new retrieval keys ────────────────
def test_study_query_requests_extended_keys_as_empty_retrieval() -> None:
    ds = DicomOperations(calling_aet="X")._build_study_query_dataset(StudyQuery())
    for attr in (
        "PatientBirthDate",
        "PatientSex",
        "StudyID",
        "ReferringPhysicianName",
        "InstitutionName",
        "StationName",
        "SOPClassesInStudy",
    ):
        assert getattr(ds, attr) == ""  # empty retrieval key


def test_series_query_requests_extended_keys() -> None:
    ds = DicomOperations(calling_aet="X")._build_series_query_dataset(
        SeriesQuery(study_instance_uid="1.2.3")
    )
    for attr in (
        "BodyPartExamined",
        "ProtocolName",
        "SeriesDate",
        "SeriesTime",
        "OperatorsName",
        "PerformedProcedureStepDescription",
    ):
        assert getattr(ds, attr) == ""


def test_image_query_requests_extended_keys() -> None:
    ds = DicomOperations(calling_aet="X")._build_image_query_dataset(
        ImageQuery(study_instance_uid="1.2.3", series_instance_uid="1.2.3.4")
    )
    for attr in ("ImageType", "ContentDate", "SliceThickness"):
        assert getattr(ds, attr) == ""


# ── parsers populate the new fields ──────────────────────────────
def test_parse_study_result_populates_extended_fields() -> None:
    ds = _ds(
        StudyInstanceUID="1.2.3",
        PatientBirthDate="19700101",
        PatientSex="M",
        StudyID="S1",
        ReferringPhysicianName="SMITH^JOHN",
        InstitutionName="HOSP",
        StationName="STN1",
        SOPClassesInStudy=MultiValue(UID, ["1.2.3", "1.2.4"]),
    )
    r = DicomOperations(calling_aet="X")._parse_study_result(ds)
    assert r.patient_birth_date == "19700101"
    assert r.patient_sex == "M"
    assert r.study_id == "S1"
    assert r.referring_physician_name == "SMITH^JOHN"
    assert r.institution_name == "HOSP"
    assert r.station_name == "STN1"
    assert r.sop_classes_in_study == ["1.2.3", "1.2.4"]


def test_parse_series_result_populates_extended_fields() -> None:
    ds = _ds(
        StudyInstanceUID="1.2.3",
        SeriesInstanceUID="1.2.3.4",
        BodyPartExamined="BRAIN",
        ProtocolName="PROT1",
        SeriesDate="20200101",
        SeriesTime="123000.00",
        OperatorsName=MultiValue(str, ["OPER^X", "OPER^Y"]),
        PerformedProcedureStepDescription="PPS desc",
    )
    r = DicomOperations(calling_aet="X")._parse_series_result(ds)
    assert r.body_part_examined == "BRAIN"
    assert r.protocol_name == "PROT1"
    assert r.series_date == "20200101"
    assert r.series_time == "123000.00"
    assert r.operator_name == ["OPER^X", "OPER^Y"]
    assert r.performed_procedure_step_description == "PPS desc"


def test_parse_series_result_single_operator_name() -> None:
    ds = _ds(StudyInstanceUID="1.2.3", SeriesInstanceUID="1.2.3.4", OperatorsName="OPER^X")
    r = DicomOperations(calling_aet="X")._parse_series_result(ds)
    assert r.operator_name == ["OPER^X"]


def test_parse_image_result_populates_extended_fields() -> None:
    ds = _ds(
        StudyInstanceUID="1.2.3",
        SeriesInstanceUID="1.2.3.4",
        SOPInstanceUID="1.2.3.4.1",
        ImageType=MultiValue(str, ["ORIGINAL", "PRIMARY"]),
        ContentDate="20200101",
        SliceThickness="2.5",
    )
    r = DicomOperations(calling_aet="X")._parse_image_result(ds)
    assert r.image_type == ["ORIGINAL", "PRIMARY"]
    assert r.content_date == "20200101"
    assert r.slice_thickness == 2.5


# ── _association ─────────────────────────────────────────────────
def test_association_applies_config_timeout_before_associating(monkeypatch) -> None:
    ae = AE(ae_title="X")
    seen: dict[str, float | None] = {}

    def fake_associate(*_args, **_kwargs) -> SimpleNamespace:
        seen.update(acse=ae.acse_timeout, dimse=ae.dimse_timeout, network=ae.network_timeout)
        return SimpleNamespace(is_established=True, release=lambda: None)

    monkeypatch.setattr(ae, "associate", fake_associate)
    cfg = AssociationConfig(
        calling_aet="X", called_aet="PACS", peer_host="127.0.0.1", peer_port=1, timeout=120.0
    )
    with DicomOperations(calling_aet="X")._association(ae, cfg):
        pass
    assert seen == {"acse": 120.0, "dimse": 120.0, "network": 120.0}


# ── retrieve_via_move ────────────────────────────────────────────
class _RecordingSCP:
    """Fake StorageSCP recording set_expected calls."""

    is_running = True

    def __init__(self) -> None:
        self.expected: list[int] = []

    def register_session(self, _key: str, **_kwargs: object) -> None:
        pass

    def set_expected(self, _key: str, count: int) -> None:
        self.expected.append(count)

    def wait_for_completion(self, _key: str, **_kwargs: object) -> None:
        pass

    def finish_session(self, _key: str) -> None:
        return None


def _retrieve_with_scripted_move(monkeypatch, statuses) -> _RecordingSCP:
    ops = DicomOperations(calling_aet="X")

    @contextmanager
    def fake_association(_ae, _cfg):
        yield SimpleNamespace(
            send_c_move=lambda *_args: iter((status, None) for status in statuses)
        )

    monkeypatch.setattr(ops, "_association", fake_association)
    scp = _RecordingSCP()
    ops.retrieve_via_move(
        AssociationConfig(calling_aet="X", called_aet="PACS", peer_host="127.0.0.1", peer_port=1),
        RetrieveRequest(
            level=QueryRetrieveLevel.SERIES,
            study_instance_uid="1.2.3",
            series_instance_uid="1.2.3.4",
        ),
        StorageConfig(mode=StorageMode.MEMORY),
        local_aet="X",
        scp=scp,
        timeout=5.0,
    )
    return scp


def test_retrieve_via_move_latches_expected_after_counterless_pending(monkeypatch) -> None:
    responses = [
        SimpleNamespace(Status=0xFF00),
        SimpleNamespace(
            Status=0xFF00, NumberOfRemainingSuboperations=2, NumberOfCompletedSuboperations=0
        ),
        SimpleNamespace(Status=0x0000, NumberOfCompletedSuboperations=2),
    ]
    scp = _retrieve_with_scripted_move(monkeypatch, responses)
    assert scp.expected == [2]


def test_retrieve_via_move_falls_back_to_final_completed_without_counters(monkeypatch) -> None:
    responses = [
        SimpleNamespace(Status=0xFF00),
        SimpleNamespace(Status=0x0000, NumberOfCompletedSuboperations=3),
    ]
    scp = _retrieve_with_scripted_move(monkeypatch, responses)
    assert scp.expected == [3]
