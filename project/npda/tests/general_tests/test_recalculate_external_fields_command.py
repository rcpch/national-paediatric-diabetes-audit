from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import AsyncMock, patch

import pytest
from django.contrib.gis.geos import Point
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command

from project.constants import AUDIT_CENTRE_EDITOR
from project.npda.forms.external_patient_validators import (
    PatientExternalValidationResult,
)
from project.npda.forms.external_visit_validators import (
    CentileAndSDS,
    VisitExternalValidationResult,
)
from project.npda.models import AuditPeriod, Submission, Visit
from project.npda.tests.factories.npda_user_factory import NPDAUserFactory
from project.npda.tests.factories.paediatrics_diabetes_unit_factory import (
    PaediatricsDiabetesUnitFactory,
)
from project.npda.tests.factories.patient_factory import PatientFactory

COMMAND = "project.npda.management.commands.recalculate_external_fields"

LOCATION_WGS84 = Point(-0.141588, 51.501009, srid=4326)
LOCATION_BNG = LOCATION_WGS84.transform(27700, clone=True)
OLD_LOCATION_WGS84 = Point(-3.17909, 51.481583, srid=4326)
OLD_LOCATION_BNG = OLD_LOCATION_WGS84.transform(27700, clone=True)

PATIENT_RESULT = PatientExternalValidationResult(
    postcode="SW1A 1AA",
    location_bng=LOCATION_BNG,
    location_wgs84=LOCATION_WGS84,
    gp_practice_ods_code="G85023",
    gp_practice_postcode="SE13 5PJ",
    index_of_multiple_deprivation_quintile=2,
)

FAILED_PATIENT_RESULT = PatientExternalValidationResult(
    postcode="SW1A 1AA",
    location_bng=None,
    location_wgs84=None,
    gp_practice_ods_code=None,
    gp_practice_postcode=None,
    index_of_multiple_deprivation_quintile=None,
)

VISIT_RESULT = VisitExternalValidationResult(
    height_result=CentileAndSDS(centile=Decimal("50.1"), sds=Decimal("0.1")),
    weight_result=CentileAndSDS(centile=Decimal("60.2"), sds=Decimal("0.2")),
    bmi=Decimal("23.1"),
    bmi_result=CentileAndSDS(centile=Decimal("70.3"), sds=Decimal("0.3")),
)

COMPLETE_PATIENT_FIELDS = {
    "postcode": "SW1A 1AA",
    "location_bng": OLD_LOCATION_BNG,
    "location_wgs84": OLD_LOCATION_WGS84,
    "gp_practice_ods_code": "G85023",
    "gp_practice_postcode": "SE13 5PJ",
    "index_of_multiple_deprivation_quintile": 5,
}

MISSING_PATIENT_FIELDS = {
    "postcode": "SW1A 1AA",
    "location_bng": None,
    "location_wgs84": None,
    "gp_practice_ods_code": "G85023",
    "gp_practice_postcode": None,
    "index_of_multiple_deprivation_quintile": None,
}


def _make_submission(audit_period, pz_code):
    pdu = PaediatricsDiabetesUnitFactory(pz_code=pz_code)
    user = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR, organisation_employers=[pz_code])
    return Submission.objects.create(
        audit_year=audit_period.start_date.year,
        audit_period=audit_period,
        submission_date=audit_period.start_date,
        submission_active=True,
        submission_by=user,
        paediatric_diabetes_unit=pdu,
    )


def _make_patient(submission, **fields):
    patient = PatientFactory(sex=1, date_of_birth=date(2012, 1, 1), **fields)
    # The factory adds a visit; tests add the visits they need explicitly
    Visit.objects.filter(patient=patient).delete()
    submission.patients.add(patient)
    return patient


def _make_visit(patient, **fields):
    defaults = {
        "visit_date": date(2026, 6, 1),
        "height_weight_observation_date": date(2026, 5, 20),
        "height": Decimal("150.0"),
        "weight": Decimal("52.0"),
        "height_centile": None,
        "height_sds": None,
        "weight_centile": None,
        "weight_sds": None,
        "bmi": None,
        "bmi_centile": None,
        "bmi_sds": None,
    }
    return Visit.objects.create(patient=patient, **(defaults | fields))


@pytest.fixture
def audit_period():
    return AuditPeriod.objects.create(
        is_open=False,
        is_visible=True,
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
        slug="2026-2027-external-fields-test",
    )


@pytest.fixture
def submission(audit_period):
    return _make_submission(audit_period, "PZ401")


def _run(*args, patient_result=PATIENT_RESULT, visit_result=VISIT_RESULT):
    stdout = StringIO()
    with (
        patch(
            f"{COMMAND}.validate_patient_async",
            AsyncMock(return_value=patient_result),
        ) as mock_patient,
        patch(
            f"{COMMAND}.validate_visit_async",
            AsyncMock(return_value=visit_result),
        ) as mock_visit,
    ):
        call_command("recalculate_external_fields", *args, stdout=stdout)
    return mock_patient, mock_visit, stdout.getvalue()


@pytest.mark.django_db
def test_audit_period_is_required():
    with pytest.raises(CommandError):
        call_command("recalculate_external_fields")


@pytest.mark.django_db
def test_unknown_audit_period_is_rejected():
    with pytest.raises(CommandError, match="Unknown audit period"):
        call_command("recalculate_external_fields", "--audit-period", "nope")


@pytest.mark.django_db
def test_fills_in_missing_patient_fields_only(audit_period, submission):
    missing = _make_patient(submission, **MISSING_PATIENT_FIELDS)
    complete = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)

    mock_patient, _, output = _run("--audit-period", audit_period.slug)

    missing.refresh_from_db()
    complete.refresh_from_db()

    assert missing.location_wgs84.equals_exact(LOCATION_WGS84, tolerance=1e-6)
    assert missing.location_bng.equals_exact(LOCATION_BNG, tolerance=1e-3)
    assert missing.index_of_multiple_deprivation_quintile == 2
    assert missing.gp_practice_ods_code == "G85023"
    assert missing.gp_practice_postcode == "SE13 5PJ"

    # Already complete, so not looked up or changed
    assert complete.index_of_multiple_deprivation_quintile == 5
    assert mock_patient.await_count == 1

    kwargs = mock_patient.await_args.kwargs
    assert kwargs["postcode"] == "SW1A 1AA"
    assert kwargs["gp_practice_ods_code"] == "G85023"
    # 2026 dataset uses the 2025 England IMD
    assert kwargs["england_imd_year"] == 2025

    assert output.strip().splitlines()[-1].startswith("Done (")


@pytest.mark.django_db
def test_only_looks_up_what_is_missing(audit_period, submission):
    # Only the IMD quintile is missing, so the GP practice is not looked up
    _make_patient(
        submission,
        **(COMPLETE_PATIENT_FIELDS | {"index_of_multiple_deprivation_quintile": None}),
    )

    mock_patient, _, _ = _run("--audit-period", audit_period.slug)

    kwargs = mock_patient.await_args.kwargs
    assert kwargs["postcode"] == "SW1A 1AA"
    assert kwargs["gp_practice_ods_code"] is None
    assert kwargs["gp_practice_postcode"] is None


@pytest.mark.django_db
def test_uses_2019_england_imd_for_2021_dataset(submission):
    audit_period_2021 = AuditPeriod.objects.create(
        is_open=False,
        is_visible=True,
        start_date=date(2025, 4, 1),
        end_date=date(2026, 3, 31),
        slug="2025-2026-external-fields-test",
    )
    submission_2021 = _make_submission(audit_period_2021, "PZ403")
    _make_patient(submission_2021, **MISSING_PATIENT_FIELDS)

    mock_patient, _, _ = _run("--audit-period", audit_period_2021.slug)

    assert mock_patient.await_args.kwargs["england_imd_year"] == 2019


@pytest.mark.django_db
def test_skips_patients_that_cannot_be_looked_up(audit_period, submission):
    _make_patient(
        submission,
        **(
            MISSING_PATIENT_FIELDS
            | {"postcode": "ZZ99 3VZ", "gp_practice_ods_code": None}
        ),
    )

    mock_patient, _, _ = _run("--audit-period", audit_period.slug)

    assert mock_patient.await_count == 0


@pytest.mark.django_db
def test_rebuild_recalculates_complete_patients(audit_period, submission):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)

    mock_patient, _, _ = _run("--audit-period", audit_period.slug, "--rebuild")

    patient.refresh_from_db()
    assert mock_patient.await_count == 1
    assert patient.index_of_multiple_deprivation_quintile == 2
    assert patient.location_wgs84.equals_exact(LOCATION_WGS84, tolerance=1e-6)


@pytest.mark.django_db
def test_rebuild_keeps_existing_values_when_lookups_fail(audit_period, submission):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)

    _run(
        "--audit-period",
        audit_period.slug,
        "--rebuild",
        patient_result=FAILED_PATIENT_RESULT,
    )

    patient.refresh_from_db()
    assert patient.index_of_multiple_deprivation_quintile == 5
    assert patient.location_wgs84.equals_exact(OLD_LOCATION_WGS84, tolerance=1e-6)
    assert patient.gp_practice_postcode == "SE13 5PJ"


@pytest.mark.django_db
def test_validation_errors_do_not_overwrite_values(audit_period, submission):
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)
    result = PatientExternalValidationResult(
        postcode=ValidationError("Invalid postcode"),
        location_bng=None,
        location_wgs84=None,
        gp_practice_ods_code=ValidationError("Unknown ODS code"),
        gp_practice_postcode=None,
        index_of_multiple_deprivation_quintile=None,
    )

    _, _, output = _run("--audit-period", audit_period.slug, patient_result=result)

    patient.refresh_from_db()
    assert patient.gp_practice_ods_code == "G85023"
    assert patient.location_wgs84 is None
    assert "GP practice 0 updated/1 failed" in output


@pytest.mark.django_db
def test_only_processes_selected_audit_period_and_pdu(audit_period, submission):
    other_period = AuditPeriod.objects.create(
        is_open=False,
        is_visible=True,
        start_date=date(2027, 4, 1),
        end_date=date(2028, 3, 31),
        slug="2027-2028-external-fields-test",
    )
    other_period_patient = _make_patient(
        _make_submission(other_period, "PZ402"), **MISSING_PATIENT_FIELDS
    )
    other_pdu_patient = _make_patient(
        _make_submission(audit_period, "PZ404"), **MISSING_PATIENT_FIELDS
    )
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    _run("--audit-period", audit_period.slug, "--pz-code", "PZ401")

    for obj in (patient, other_period_patient, other_pdu_patient):
        obj.refresh_from_db()

    assert patient.index_of_multiple_deprivation_quintile == 2
    assert other_period_patient.index_of_multiple_deprivation_quintile is None
    assert other_pdu_patient.index_of_multiple_deprivation_quintile is None


@pytest.mark.django_db
def test_fills_in_missing_visit_centiles(audit_period, submission):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    missing = _make_visit(patient)
    complete = _make_visit(
        patient,
        height_centile=Decimal("1.0"),
        height_sds=Decimal("1.0"),
        weight_centile=Decimal("1.0"),
        weight_sds=Decimal("1.0"),
        bmi=Decimal("1.0"),
        bmi_centile=Decimal("1.0"),
        bmi_sds=Decimal("1.0"),
    )

    _, mock_visit, _ = _run("--audit-period", audit_period.slug)

    missing.refresh_from_db()
    complete.refresh_from_db()

    assert missing.height_centile == Decimal("50.1")
    assert missing.height_sds == Decimal("0.1")
    assert missing.weight_centile == Decimal("60.2")
    assert missing.bmi == Decimal("23.1")
    assert missing.bmi_centile == Decimal("70.3")
    assert missing.bmi_sds == Decimal("0.3")

    assert complete.height_centile == Decimal("1.0")
    assert mock_visit.await_count == 1

    # Centiles are calculated at the measurement date, not the visit date
    kwargs = mock_visit.await_args.kwargs
    assert kwargs["observation_date"] == date(2026, 5, 20)
    assert kwargs["birth_date"] == date(2012, 1, 1)
    assert kwargs["sex"] == 1


@pytest.mark.django_db
def test_skips_visits_without_an_observation_date(audit_period, submission):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    _make_visit(patient, height_weight_observation_date=None)

    _, mock_visit, _ = _run("--audit-period", audit_period.slug)

    assert mock_visit.await_count == 0


@pytest.mark.django_db
def test_rebuild_keeps_existing_visit_values_when_lookups_fail(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(
        patient,
        height_centile=Decimal("1.0"),
        height_sds=Decimal("1.0"),
    )

    _run(
        "--audit-period",
        audit_period.slug,
        "--rebuild",
        visit_result=VisitExternalValidationResult(None, None, None, None),
    )

    visit.refresh_from_db()
    assert visit.height_centile == Decimal("1.0")
    assert visit.height_sds == Decimal("1.0")


@pytest.mark.django_db
def test_dry_run_makes_no_calls_and_saves_nothing(audit_period, submission):
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)
    _make_visit(patient)

    mock_patient, mock_visit, output = _run(
        "--audit-period", audit_period.slug, "--dry-run"
    )

    patient.refresh_from_db()
    assert patient.index_of_multiple_deprivation_quintile is None
    assert mock_patient.await_count == 0
    assert mock_visit.await_count == 0
    assert "[DRY RUN]" in output
    assert "Would look up 1 patient(s)" in output
    assert "1 visit(s)" in output


@pytest.mark.django_db
def test_an_error_for_one_patient_does_not_stop_the_run(audit_period, submission):
    first = _make_patient(submission, **MISSING_PATIENT_FIELDS)
    second = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    stdout, stderr = StringIO(), StringIO()
    with (
        patch(
            f"{COMMAND}.validate_patient_async",
            AsyncMock(side_effect=[RuntimeError("boom"), PATIENT_RESULT]),
        ),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(return_value=VISIT_RESULT)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=stdout,
            stderr=stderr,
        )

    first.refresh_from_db()
    second.refresh_from_db()
    quintiles = {
        first.index_of_multiple_deprivation_quintile,
        second.index_of_multiple_deprivation_quintile,
    }
    assert quintiles == {None, 2}
    assert "boom" in stderr.getvalue()
    assert "1 errors" in stdout.getvalue()
