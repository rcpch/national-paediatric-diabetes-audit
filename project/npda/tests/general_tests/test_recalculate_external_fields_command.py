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
from project.npda.models import AuditPeriod, Patient, Submission, Visit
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
    assert "GP practice 0 updated, 1 failed" in output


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
    failing = _make_patient(
        submission, **(MISSING_PATIENT_FIELDS | {"postcode": "CF10 3NQ"})
    )
    working = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    async def validate(postcode, **kwargs):
        if postcode == "CF10 3NQ":
            raise RuntimeError("boom")
        return PATIENT_RESULT

    stdout, stderr = StringIO(), StringIO()
    with (
        patch(f"{COMMAND}.validate_patient_async", AsyncMock(side_effect=validate)),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(return_value=VISIT_RESULT)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=stdout,
            stderr=stderr,
        )

    failing.refresh_from_db()
    working.refresh_from_db()
    assert failing.index_of_multiple_deprivation_quintile is None
    assert failing.location_wgs84 is None
    assert working.index_of_multiple_deprivation_quintile == 2
    assert "boom" in stderr.getvalue()
    assert "IMD quintile 1 updated, 1 errors" in stdout.getvalue()


@pytest.mark.django_db
def test_imd_error_does_not_stop_location_or_gp_being_filled_in(
    audit_period, submission
):
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    async def validate(postcode, gp_practice_ods_code, lookup_imd, **kwargs):
        if lookup_imd:
            raise RuntimeError("Census Platform timed out")
        return PATIENT_RESULT

    with (
        patch(
            f"{COMMAND}.validate_patient_async", AsyncMock(side_effect=validate)
        ) as mock_patient,
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(return_value=VISIT_RESULT)),
    ):
        stdout, stderr = StringIO(), StringIO()
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=stdout,
            stderr=stderr,
        )

    patient.refresh_from_db()
    assert patient.location_wgs84.equals_exact(LOCATION_WGS84, tolerance=1e-6)
    assert patient.gp_practice_postcode == "SE13 5PJ"
    assert patient.index_of_multiple_deprivation_quintile is None
    assert "Census Platform timed out" in stderr.getvalue()

    # One combined call, then one per field group
    assert mock_patient.await_count == 4
    location_call = next(
        call
        for call in mock_patient.await_args_list[1:]
        if call.kwargs["postcode"] and not call.kwargs["lookup_imd"]
    )
    assert location_call.kwargs["gp_practice_ods_code"] is None


@pytest.mark.django_db
def test_gp_error_does_not_stop_location_and_imd_being_filled_in(
    audit_period, submission
):
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    async def validate(postcode, gp_practice_ods_code, **kwargs):
        if gp_practice_ods_code:
            raise RuntimeError("ODS API down")
        return PATIENT_RESULT

    with (
        patch(f"{COMMAND}.validate_patient_async", AsyncMock(side_effect=validate)),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(return_value=VISIT_RESULT)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=StringIO(),
            stderr=StringIO(),
        )

    patient.refresh_from_db()
    assert patient.index_of_multiple_deprivation_quintile == 2
    assert patient.location_wgs84 is not None
    assert patient.gp_practice_postcode is None


@pytest.mark.django_db
def test_visit_error_in_one_measurement_does_not_stop_the_others(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(patient)

    async def validate(height, weight, **kwargs):
        # Fails for the combined call, the height call and the BMI call, which
        # all need the height
        if height is not None:
            raise RuntimeError("height lookup failed")
        return VISIT_RESULT

    with (
        patch(
            f"{COMMAND}.validate_patient_async",
            AsyncMock(return_value=PATIENT_RESULT),
        ),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(side_effect=validate)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=StringIO(),
            stderr=StringIO(),
        )

    visit.refresh_from_db()
    # Only the weight lookup works without the height
    assert visit.weight_centile == Decimal("60.2")
    assert visit.height_centile is None
    assert visit.bmi is None


@pytest.mark.django_db
def test_does_not_overwrite_a_patient_whose_postcode_changed_during_lookup(
    audit_period, submission
):
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    async def validate(**kwargs):
        # Someone edits the patient while the lookup runs
        await Patient.objects.filter(pk=patient.pk).aupdate(postcode="CF10 3NQ")
        return PATIENT_RESULT

    with (
        patch(f"{COMMAND}.validate_patient_async", AsyncMock(side_effect=validate)),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(return_value=VISIT_RESULT)),
    ):
        stdout = StringIO()
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=stdout,
        )

    patient.refresh_from_db()
    assert patient.location_wgs84 is None
    assert patient.index_of_multiple_deprivation_quintile is None
    # The GP practice lookup did not use the postcode, so is still saved
    assert patient.gp_practice_postcode == "SE13 5PJ"
    assert "location 0 updated, 1 changed" in stdout.getvalue()
    assert "IMD quintile 0 updated, 1 changed" in stdout.getvalue()


@pytest.mark.django_db
def test_does_not_overwrite_a_value_filled_in_during_lookup(audit_period, submission):
    patient = _make_patient(submission, **MISSING_PATIENT_FIELDS)

    async def validate(**kwargs):
        # The patient is saved through the form while the lookup runs
        await Patient.objects.filter(pk=patient.pk).aupdate(
            index_of_multiple_deprivation_quintile=4
        )
        return PATIENT_RESULT

    with (
        patch(f"{COMMAND}.validate_patient_async", AsyncMock(side_effect=validate)),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(return_value=VISIT_RESULT)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=StringIO(),
        )

    patient.refresh_from_db()
    assert patient.index_of_multiple_deprivation_quintile == 4
    assert patient.location_wgs84 is not None


@pytest.mark.django_db
def test_does_not_overwrite_a_visit_whose_measurements_changed_during_lookup(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(patient)

    async def validate(**kwargs):
        await Visit.objects.filter(pk=visit.pk).aupdate(height=Decimal("160.0"))
        return VISIT_RESULT

    with (
        patch(
            f"{COMMAND}.validate_patient_async",
            AsyncMock(return_value=PATIENT_RESULT),
        ),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(side_effect=validate)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=StringIO(),
        )

    visit.refresh_from_db()
    # Height and BMI used the old height, so are left alone
    assert visit.height_centile is None
    assert visit.bmi is None
    # The weight centile did not use the height
    assert visit.weight_centile == Decimal("60.2")


@pytest.mark.django_db
def test_does_not_overwrite_a_visit_whose_patient_changed_during_lookup(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(patient)

    async def validate(**kwargs):
        await Patient.objects.filter(pk=patient.pk).aupdate(sex=2)
        return VISIT_RESULT

    with (
        patch(
            f"{COMMAND}.validate_patient_async",
            AsyncMock(return_value=PATIENT_RESULT),
        ),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(side_effect=validate)),
    ):
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=StringIO(),
        )

    visit.refresh_from_db()
    assert visit.height_centile is None
    assert visit.weight_centile is None
    assert visit.bmi is None


@pytest.mark.django_db
def test_rebuild_does_not_clear_values_when_the_api_returns_nulls(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(
        patient,
        height_centile=Decimal("1.0"),
        height_sds=Decimal("1.0"),
        weight_centile=Decimal("2.0"),
        weight_sds=Decimal("2.0"),
        bmi=Decimal("23.1"),
        bmi_centile=Decimal("3.0"),
        bmi_sds=Decimal("3.0"),
    )
    result = VisitExternalValidationResult(
        # No centile or SDS at all
        height_result=CentileAndSDS(centile=None, sds=None),
        # A centile without its SDS
        weight_result=CentileAndSDS(centile=Decimal("60.2"), sds=None),
        bmi=Decimal("23.1"),
        bmi_result=CentileAndSDS(centile=None, sds=None),
    )

    _, _, output = _run(
        "--audit-period", audit_period.slug, "--rebuild", visit_result=result
    )

    visit.refresh_from_db()
    assert visit.height_centile == Decimal("1.0")
    assert visit.height_sds == Decimal("1.0")
    # The centile is saved, the SDS kept
    assert visit.weight_centile == Decimal("60.2")
    assert visit.weight_sds == Decimal("2.0")
    assert visit.bmi_centile == Decimal("3.0")
    assert visit.bmi_sds == Decimal("3.0")

    assert "height centile 0 updated, 1 failed" in output
    # Partial results count as failed so a rerun is expected
    assert "weight centile 0 updated, 1 failed" in output
    assert "BMI 0 updated, 1 failed" in output


@pytest.mark.django_db
def test_missing_mode_only_writes_missing_fields_of_a_group(audit_period, submission):
    patient = _make_patient(
        submission,
        **(
            COMPLETE_PATIENT_FIELDS
            | {"gp_practice_ods_code": "G85023 ", "gp_practice_postcode": None}
        ),
    )
    visit = _make_visit(
        patient,
        height_centile=Decimal("1.0"),
        height_sds=Decimal("1.0"),
        weight_centile=Decimal("2.0"),
        weight_sds=Decimal("2.0"),
        bmi=Decimal("20.0"),
        bmi_centile=None,
        bmi_sds=Decimal("3.0"),
    )

    _, mock_visit, _ = _run("--audit-period", audit_period.slug)

    patient.refresh_from_db()
    visit.refresh_from_db()

    # Only the missing GP postcode is filled in, not the existing ODS code
    assert patient.gp_practice_ods_code == "G85023 "
    assert patient.gp_practice_postcode == "SE13 5PJ"

    # Only the missing BMI centile is filled in
    assert visit.bmi == Decimal("20.0")
    assert visit.bmi_sds == Decimal("3.0")
    assert visit.bmi_centile == Decimal("70.3")

    # Only the BMI centile is looked up
    assert mock_visit.await_args.kwargs["centiles"] == {"bmi"}


@pytest.mark.django_db
def test_missing_mode_leaves_a_group_alone_if_a_field_is_filled_during_lookup(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(patient)

    async def validate(**kwargs):
        # Saved through the form while the lookup runs
        await Visit.objects.filter(pk=visit.pk).aupdate(height_sds=Decimal("9.9"))
        return VISIT_RESULT

    with (
        patch(
            f"{COMMAND}.validate_patient_async",
            AsyncMock(return_value=PATIENT_RESULT),
        ),
        patch(f"{COMMAND}.validate_visit_async", AsyncMock(side_effect=validate)),
    ):
        stdout = StringIO()
        call_command(
            "recalculate_external_fields",
            "--audit-period",
            audit_period.slug,
            stdout=stdout,
        )

    visit.refresh_from_db()
    assert visit.height_sds == Decimal("9.9")
    assert visit.height_centile is None
    assert "height centile 0 updated, 1 changed" in stdout.getvalue()
    assert visit.weight_centile == Decimal("60.2")


@pytest.mark.django_db
def test_missing_bmi_alone_is_calculated_without_calling_the_api(
    audit_period, submission
):
    patient = _make_patient(submission, **COMPLETE_PATIENT_FIELDS)
    visit = _make_visit(
        patient,
        height_centile=Decimal("1.0"),
        height_sds=Decimal("1.0"),
        weight_centile=Decimal("2.0"),
        weight_sds=Decimal("2.0"),
        bmi=None,
        bmi_centile=Decimal("3.0"),
        bmi_sds=Decimal("3.0"),
    )

    _, mock_visit, _ = _run("--audit-period", audit_period.slug)

    visit.refresh_from_db()
    assert visit.bmi == Decimal("23.1")
    assert visit.bmi_centile == Decimal("3.0")
    assert mock_visit.await_count == 1
    # No centiles requested, so the validator makes no API calls
    assert mock_visit.await_args.kwargs["centiles"] == set()
