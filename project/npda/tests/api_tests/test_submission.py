from datetime import timedelta
from secrets import token_urlsafe
from types import SimpleNamespace

import pytest
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application
from rest_framework.test import APIClient

from project.npda.api.models import PDUAccessTokenProfile
from project.npda.models import (
    AuditPeriod,
    NPDAUser,
    PaediatricDiabetesUnit,
    Patient,
    Submission,
    Transfer,
    Visit,
)
from project.npda.tests.constants_for_tests import ALDER_HEY_PZ_CODE
from project.npda.tests.factories.patient_factory import VALID_FIELDS, PatientFactory
from project.npda.tests.factories.visit_factory import VisitFactory
from project.npda.tests.UserDataClasses import (
    test_user_audit_centre_coordinator_data,
    test_user_audit_centre_editor_data,
    test_user_audit_centre_reader_data,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup_api():
    def setup(
        pz=ALDER_HEY_PZ_CODE,
        slug="2026-2027",
        role=test_user_audit_centre_editor_data.role,
    ):
        pdu = PaediatricDiabetesUnit.objects.get(pz_code=pz)
        user = NPDAUser.objects.get(
            organisation_employers__pz_code=pz,
            role=role,
        )
        period = AuditPeriod.objects.get(slug=slug)
        submission = Submission.objects.create(
            audit_period=period,
            audit_year=period.audit_year(),
            submission_by=user,
            submission_date=timezone.now(),
            paediatric_diabetes_unit=pdu,
        )
        application = Application.objects.create(
            name="Synthetic supplier",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_CLIENT_CREDENTIALS,
        )
        token = AccessToken.objects.create(
            application=application,
            user=user,
            token=token_urlsafe(),
            expires=timezone.now() + timedelta(hours=1),
            scope="patient:read patient:write",
        )
        profile = PDUAccessTokenProfile.objects.create(
            access_token=token, paediatric_diabetes_unit=pdu, access_level="readwrite"
        )
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.token}")
        return SimpleNamespace(
            client=client,
            period=period,
            submission=submission,
            token=token,
            profile=profile,
            user=user,
            pdu=pdu,
            url=f"/api/v1/{slug}/patients/",
        )

    return setup


@pytest.fixture
def api(setup_api):
    return setup_api()


def add_patient(api, **kwargs):
    patient = PatientFactory(
        transfer__paediatric_diabetes_unit=api.pdu, visit=None, **kwargs
    )
    api.submission.add_patient(patient)
    return patient


def patient_data():
    return {k: v for k, v in VALID_FIELDS.items() if not k.startswith("location_")}


@pytest.mark.parametrize(
    "state",
    [
        "none",
        "invalid",
        "expired",
        "revoked",
        "missing",
        "inactive",
        "retired_unit",
        "removed",
        "write_only",
    ],
)
def test_read_requires_current_grant(api, state):
    add_patient(api)
    if state == "none":
        api.client.credentials()
    elif state == "invalid":
        api.client.credentials(HTTP_AUTHORIZATION="Bearer synthetic-invalid")
    elif state == "expired":
        api.token.expires = timezone.now() - timedelta(minutes=1)
        api.token.save()
    elif state == "revoked":
        api.profile.revoke()
        api.profile.refresh_from_db()
        assert api.profile.revoked_at is not None
    elif state == "missing":
        api.profile.delete()
    elif state == "inactive":
        api.user.is_active = False
        api.user.save()
    elif state == "retired_unit":
        api.pdu.active = False
        api.pdu.save()
    elif state == "removed":
        api.user.organisation_employers.clear()
    else:
        api.token.scope = "patient:write"
        api.token.save()
    assert api.client.get(api.url).status_code in (401, 403)
    assert api.client.post(api.url, {}, format="json").status_code in (401, 403)


@pytest.mark.parametrize(
    "role",
    [
        test_user_audit_centre_reader_data.role,
        test_user_audit_centre_coordinator_data.role,
        test_user_audit_centre_editor_data.role,
    ],
)
def test_user_permissions_still_apply(setup_api, role):
    api = setup_api(role=role)
    patient = add_patient(api)
    for path in (api.url, f"{api.url}{patient.nhs_number}/visits/"):
        assert api.client.get(path).status_code == 200
        if role == test_user_audit_centre_reader_data.role:
            assert api.client.post(path, {}, format="json").status_code == 403


@pytest.mark.parametrize("state", ["missing", "other_unit", "left", "shared"])
def test_transfer_and_submission_restrictions(api, state):
    patient = add_patient(api)
    transfer = Transfer.objects.get(patient=patient)
    if state == "missing":
        transfer.delete()
    elif state == "other_unit":
        transfer.paediatric_diabetes_unit = PaediatricDiabetesUnit.objects.get(
            pz_code="PZ196"
        )
        transfer.save()
    elif state == "left":
        transfer.date_leaving_service = api.period.start_date
        transfer.save()
    else:
        old = Submission.objects.get(pk=api.submission.pk)
        old.pk = None
        old.submission_active = False
        old.save()
        old.patients.add(patient)
    path = f"{api.url}{patient.nhs_number}/"
    if state in ("missing", "other_unit"):
        assert api.client.get(api.url).json() == []
        assert api.client.get(path).status_code == 404
        assert api.client.get(path + "visits/").status_code == 404
        expected = 404
    else:
        expected = 403
    assert api.client.patch(path, {}, format="json").status_code == expected
    assert api.client.post(path + "visits/", {}, format="json").status_code == expected


@pytest.mark.parametrize("state", ["closed", "hidden", "inactive", "ambiguous"])
def test_unavailable_submission(api, state):
    if state == "closed":
        api.period.is_open = False
    elif state == "hidden":
        api.period.is_visible = False
    elif state == "inactive":
        api.submission.submission_active = False
    else:
        api.submission.pk = None
    api.period.save()
    api.submission.save()
    assert api.client.get(api.url).status_code == 404
    assert api.client.post(api.url, patient_data(), format="json").status_code == 404
    assert not Patient.objects.exists()


@pytest.mark.parametrize("state", ["read_only", "scope", "csv"])
def test_write_requires_authority(api, state):
    if state == "read_only":
        api.profile.access_level = "readonly"
        api.profile.save()
    elif state == "scope":
        api.token.scope = "patient:read"
        api.token.save()
    else:
        api.submission.csv_file_name = "synthetic.csv"
        api.submission.save()
    patient = add_patient(api)
    url = f"{api.url}{patient.nhs_number}/visits/"
    for path in (api.url, url):
        assert api.client.get(path).status_code == 200
        assert api.client.post(path, {}, format="json").status_code == 403
    assert not Visit.objects.exists()


@pytest.mark.parametrize("other", ["unit", "period"])
def test_shared_identifier_does_not_mix_records(api, setup_api, other):
    second = setup_api("PZ196") if other == "unit" else setup_api(slug="2024-2025")
    first = add_patient(second)
    foreign = VisitFactory(patient=first, visit_date=second.period.start_date)
    url = f"{api.url}{first.nhs_number}/"
    assert api.client.get(api.url).json() == []
    assert api.client.get(url).status_code == 404
    assert api.client.get(url + "visits/").status_code == 404
    local = add_patient(api, nhs_number=first.nhs_number)
    visit = VisitFactory(patient=local, visit_date=api.period.start_date)
    assert len(api.client.get(api.url).json()) == 1
    assert [v["id"] for v in api.client.get(url + "visits/").json()] == [visit.pk]
    assert api.client.get(f"{url}visits/{foreign.pk}/").status_code == 404
    assert (
        api.client.patch(f"{url}visits/{foreign.pk}/", {}, format="json").status_code
        == 404
    )


def test_jersey(setup_api):
    api = setup_api("PZ248")
    data = patient_data()
    assert api.client.post(api.url, data, format="json").status_code == 400
    del data["nhs_number"]
    data["unique_reference_number"] = "00123456"
    response = api.client.post(api.url, data, format="json")
    assert response.status_code == 201, response.data
    patient = api.submission.patients.get()
    url = api.url + "00123456/"
    result = api.client.get(url)
    assert result.json()["unique_reference_number"] == patient.unique_reference_number
    assert "nhs_number" not in result.json()
    assert api.client.get(url + "visits/").json() == []
    assert api.client.post(api.url, data, format="json").status_code == 400
    assert api.submission.patients.count() == 1


def test_visit_belongs_to_selected_patient(api):
    first = add_patient(api)
    second = add_patient(api)
    visit = VisitFactory(patient=first, visit_date=api.period.start_date)
    path = f"{api.url}{second.nhs_number}/visits/{visit.pk}/"
    assert api.client.get(path).status_code == 404
    assert api.client.patch(path, {}, format="json").status_code == 404


def test_patient_creation_rolls_back_on_submission_error(api, monkeypatch):
    from django.core.exceptions import ValidationError

    def reject(self, patient):
        raise ValidationError("Duplicate patient")

    monkeypatch.setattr(Submission, "add_patient", reject)
    result = api.client.post(api.url, patient_data(), format="json")
    assert result.status_code == 400
    assert not Patient.objects.exists()
    assert not Transfer.objects.exists()


def test_patient_round_trip(api):
    data = patient_data()
    result = api.client.post(api.url, data, format="json")
    assert result.status_code == 201, result.data
    patient = api.submission.patients.get()
    assert Transfer.objects.get(patient=patient).paediatric_diabetes_unit == api.pdu
    assert api.client.post(api.url, data, format="json").status_code == 400
    assert Patient.objects.count() == Transfer.objects.count() == 1
    path = f"{api.url}{patient.nhs_number}/"
    response = api.client.get(path)
    assert response.status_code == 200
    assert all(
        response.has_header(k)
        for k in ("X-Request-ID", "X-NPDA-Timestamp", "X-NPDA-Version")
    )
    assert "location_bng" not in response.json()
    assert (
        api.client.patch(path, {"nhs_number": "different"}, format="json").status_code
        == 400
    )
    result = api.client.patch(path, {"sex": 2}, format="json")
    assert result.status_code == 200, result.data
    patient.refresh_from_db()
    assert patient.sex == 2 and patient.date_of_birth == data["date_of_birth"]
    assert api.client.delete(path).status_code == 405


@pytest.mark.parametrize(
    "slug,active,obsolete",
    [
        ("2024-2025", "treatment", "insulin_regimen"),
        ("2026-2027", "insulin_regimen", "treatment"),
    ],
)
def test_visit_round_trip(setup_api, slug, active, obsolete):
    api = setup_api(slug=slug)
    patient = add_patient(api, date_of_birth="2014-04-01", diagnosis_date="2020-04-01")
    url = f"{api.url}{patient.nhs_number}/visits/"
    day = api.period.start_date.isoformat()
    data = {
        "visit_date": day,
        "height": 150,
        "weight": 50,
        "height_weight_observation_date": day,
        active: 1,
    }
    for invalid in ({}, {**data, obsolete: 1}, {**data, "visit_date": "2019-01-01"}):
        assert api.client.post(url, invalid, format="json").status_code == 400
    assert not Visit.objects.exists()
    result = api.client.post(url, data, format="json")
    assert result.status_code == 201, result.data
    visit = Visit.objects.get()
    assert visit.patient == patient
    detail = f"{url}{visit.pk}/"
    record = api.client.get(detail).json()
    assert record[active] == 1 and obsolete not in record
    assert record["id"] == visit.pk and record["bmi"] is not None
    assert record.get("hba1c_format") is None
    result = api.client.patch(detail, {"height": 151}, format="json")
    assert result.status_code == 200, result.data
    visit.refresh_from_db()
    assert visit.height == 151 and visit.weight == 50 and getattr(visit, active) == 1
    assert api.client.put(detail, data, format="json").status_code == 200
    assert api.client.delete(detail).status_code == 405
