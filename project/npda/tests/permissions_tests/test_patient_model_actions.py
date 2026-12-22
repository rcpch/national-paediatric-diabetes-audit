from http import HTTPStatus

import pytest

# Django imports
from django.apps import apps
from django.db import IntegrityError, transaction
from django.urls import reverse

# RCPCH imports
from project.constants import AUDIT_CENTRE_COORDINATOR, RCPCH_AUDIT_TEAM
from project.npda.models import AuditPeriod, NPDAUser, Submission
from project.npda.models.organisation_employer import OrganisationEmployer
from project.npda.models.paediatric_diabetes_unit import PaediatricDiabetesUnit
from project.npda.tests.factories.patient_factory import PatientFactory
from project.npda.tests.factories.visit_factory import VisitFactory
from project.npda.tests.utils import login_and_verify_user

GOSH_PZ_CODE = "PZ196"
ALDER_HEY_PZ_CODE = "PZ074"


def create_submission_with_patient(user):
    audit_period = AuditPeriod.objects.get_default_audit_period()

    submission = Submission.objects.create(
        audit_year=audit_period.audit_year(),
        audit_period=audit_period,
        submission_date=f"{audit_period.audit_year()}-04-01T00:00:00Z",
        submission_active=True,
        submission_by=user,
        paediatric_diabetes_unit=user.organisation_employers.first(),
    )
    Transfer = apps.get_model("npda.Transfer")
    patient = PatientFactory()
    # Update the transfer to match the user's PDU
    Transfer.objects.filter(patient=patient).update(
        paediatric_diabetes_unit=user.organisation_employers.first()
    )
    submission.patients.add(patient)

    return patient


@pytest.fixture
def patient_scope(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, db
):
    coordinator = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=AUDIT_CENTRE_COORDINATOR
    ).first()
    patient = create_submission_with_patient(coordinator)
    return coordinator, patient, patient.submissions.get()


@pytest.mark.parametrize("privileged", [False, True])
def test_visit_list_hidden_period(patient_scope, client, privileged):
    user, patient, submission = patient_scope
    period = submission.audit_period
    period.is_visible = False
    period.is_open = False
    period.save()
    if privileged:
        user = NPDAUser.objects.filter(role=RCPCH_AUDIT_TEAM).first()
    client = login_and_verify_user(client, user)
    url = reverse(
        "pdu-patient-visits",
        kwargs={
            "audit_period": period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "patient_id": patient.pk,
        },
    )
    assert client.get(url).status_code == (200 if privileged else 403)


@pytest.mark.parametrize("other_pdu", [False, True])
def test_database_rejects_second_transfer(patient_scope, other_pdu):
    _, patient, _ = patient_scope
    transfer = patient.paediatric_diabetes_units.get()
    transfer.pk = None
    if other_pdu:
        transfer.paediatric_diabetes_unit = PaediatricDiabetesUnit.objects.get(
            pz_code=GOSH_PZ_CODE
        )
    with (
        pytest.raises(IntegrityError, match="unique_transfer_per_patient"),
        transaction.atomic(),
    ):
        transfer.save()
    assert patient.paediatric_diabetes_units.count() == 1


@pytest.mark.parametrize("state", ["missing", "wrong_pdu"])
def test_patient_requires_unambiguous_transfer(patient_scope, client, state):
    user, patient, submission = patient_scope
    transfer = patient.paediatric_diabetes_units.get()
    if state == "missing":
        transfer.delete()
    else:
        transfer.paediatric_diabetes_unit = PaediatricDiabetesUnit.objects.get(
            pz_code=GOSH_PZ_CODE
        )
        transfer.save()
    client = login_and_verify_user(client, user)
    url = reverse(
        "pdu-patient-update",
        kwargs={
            "audit_period": submission.audit_period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "pk": patient.pk,
        },
    )
    assert client.get(url).status_code == (403 if state == "wrong_pdu" else 404)


@pytest.mark.parametrize("actor", ["coordinator", "audit", "superuser"])
def test_patient_must_match_selected_pdu(patient_scope, client, actor):
    user, patient, submission = patient_scope
    if actor == "coordinator":
        OrganisationEmployer.objects.create(
            npda_user=user,
            paediatric_diabetes_unit=PaediatricDiabetesUnit.objects.get(
                pz_code=GOSH_PZ_CODE
            ),
            is_primary_employer=False,
        )
    elif actor == "audit":
        user = NPDAUser.objects.filter(role=RCPCH_AUDIT_TEAM).first()
    else:
        user.is_superuser = True
        user.save()
    client = login_and_verify_user(client, user)
    kwargs = {"audit_period": submission.audit_period.slug, "pz_code": GOSH_PZ_CODE}
    assert client.get(reverse("pdu-patients", kwargs=kwargs)).status_code == 200
    for name, ids in [
        ("pdu-patient-update", {"pk": patient.pk}),
        ("pdu-patient-visits", {"patient_id": patient.pk}),
    ]:
        assert client.get(reverse(name, kwargs=kwargs | ids)).status_code == 403
    assert (
        client.post(
            reverse("pdu-patient-delete", kwargs=kwargs | {"pk": patient.pk})
        ).status_code
        == 403
    )
    patient.refresh_from_db()


@pytest.mark.parametrize("reason", ["wrong_period", "wrong_submission_pdu", "inactive"])
def test_patient_writes_require_matching_active_submission(
    patient_scope, client, reason
):
    user, patient, submission = patient_scope
    period = submission.audit_period
    if reason == "wrong_period":
        period = AuditPeriod.objects.exclude(pk=period.pk).filter(is_open=True).first()
    elif reason == "wrong_submission_pdu":
        submission.paediatric_diabetes_unit = PaediatricDiabetesUnit.objects.get(
            pz_code=GOSH_PZ_CODE
        )
        submission.save()
    else:
        submission.submission_active = False
        submission.save()
    visit = VisitFactory(patient=patient)
    client = login_and_verify_user(client, user)
    kwargs = {"audit_period": period.slug, "pz_code": ALDER_HEY_PZ_CODE}
    visit_ids = {"patient_id": patient.pk, "pk": visit.pk}
    for name, ids in [
        ("pdu-patient-update", {"pk": patient.pk}),
        ("pdu-visit-create", {"patient_id": patient.pk}),
        ("pdu-visit-update", visit_ids),
        ("pdu-visit-delete", visit_ids),
        ("pdu-patient-delete", {"pk": patient.pk}),
    ]:
        assert client.post(reverse(name, kwargs=kwargs | ids)).status_code == 403
    patient.refresh_from_db()
    visit.refresh_from_db()
    url = reverse("pdu-patient-visits", kwargs=kwargs | {"patient_id": patient.pk})
    response = client.get(url)
    assert response.status_code == (200 if reason == "inactive" else 403)
    if reason == "inactive":
        assert not response.context["can_use_questionnaire"]


def test_visible_closed_period_allows_read_only(patient_scope, client):
    user, patient, submission = patient_scope
    period = submission.audit_period
    period.is_open = False
    period.is_visible = True
    period.save()
    client = login_and_verify_user(client, user)
    kwargs = {"audit_period": period.slug, "pz_code": ALDER_HEY_PZ_CODE}
    visit = VisitFactory(patient=patient, visit_date=period.start_date)
    VisitFactory(patient=PatientFactory(), visit_date=period.start_date)
    response = client.get(
        reverse("pdu-patient-visits", kwargs=kwargs | {"patient_id": patient.pk})
    )
    assert response.status_code == 200
    assert not response.context["can_use_questionnaire"]
    assert list(response.context["object_list"]) == [visit]
    assert (
        client.post(
            reverse("pdu-patient-delete", kwargs=kwargs | {"pk": patient.pk})
        ).status_code
        == 403
    )
    patient.refresh_from_db()


@pytest.mark.django_db
def test_users_only_see_patients_from_their_pdu_using_session_url(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    """Except for RCPCH_AUDIT_TEAM, users should only see patients from their own PDU."""

    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    gosh_patient = create_submission_with_patient(gosh_user)
    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, ah_user)
    response = client.get(
        reverse(
            "pdu-patients",
            kwargs={
                "audit_period": AuditPeriod.objects.get_default_audit_period().slug,
                "pz_code": ALDER_HEY_PZ_CODE,
            },
        )
    )

    assert response.status_code == HTTPStatus.OK

    patients = response.context_data["object_list"]

    assert len(patients) == 1
    assert patients.first().pk == ah_patient.pk


@pytest.mark.django_db
def test_users_only_see_patients_from_their_pdu_using_data_url(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    """Except for RCPCH_AUDIT_TEAM, users should only see patients from their own PDU."""

    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    gosh_patient = create_submission_with_patient(gosh_user)
    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, ah_user)
    audit_period = AuditPeriod.objects.get_default_audit_period()
    url = reverse(
        "pdu-patients",
        kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
    )

    response = client.get(url)

    assert response.status_code == HTTPStatus.OK

    patients = response.context_data["object_list"]

    assert len(patients) == 1
    assert patients.first().pk == ah_patient.pk


@pytest.mark.django_db
def test_users_cannot_see_patients_from_other_pdu_using_data_url(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    """Except for RCPCH_AUDIT_TEAM, users should only see patients from their own PDU."""

    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    gosh_patient = create_submission_with_patient(gosh_user)
    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, ah_user)
    audit_period = AuditPeriod.objects.get_default_audit_period()
    url = reverse(
        "pdu-patients",
        kwargs={"audit_period": audit_period.slug, "pz_code": GOSH_PZ_CODE},
    )

    response = client.get(url)

    assert response.status_code == HTTPStatus.FORBIDDEN
    assert "context_data" not in response


@pytest.mark.django_db
def test_users_can_only_edit_patients_from_their_own_pdu(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, gosh_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()
    url = reverse(
        "pdu-patient-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "pk": ah_patient.pk,
        },
    )
    response = client.get(url)

    assert response.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.django_db
def test_rcpch_audit_team_can_edit_patients_from_any_pdu(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    rcpch_user = NPDAUser.objects.filter(role=RCPCH_AUDIT_TEAM).first()

    gosh_patient = create_submission_with_patient(gosh_user)
    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, rcpch_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()

    gosh_url = reverse(
        "pdu-patient-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": GOSH_PZ_CODE,
            "pk": gosh_patient.pk,
        },
    )
    assert client.get(gosh_url).status_code == HTTPStatus.OK

    ah_url = reverse(
        "pdu-patient-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "pk": ah_patient.pk,
        },
    )
    assert client.get(ah_url).status_code == HTTPStatus.OK


@pytest.mark.django_db
def test_users_can_only_see_patient_visits_from_their_own_pdu(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, gosh_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()
    url = reverse(
        "pdu-patient-visits",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "patient_id": ah_patient.pk,
        },
    )

    response = client.get(url)

    assert response.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.django_db
def test_rcpch_audit_team_can_see_visits_from_all_pdus(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    rcpch_user = NPDAUser.objects.filter(role=RCPCH_AUDIT_TEAM).first()

    gosh_patient = create_submission_with_patient(gosh_user)
    ah_patient = create_submission_with_patient(ah_user)

    client = login_and_verify_user(client, rcpch_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()
    gosh_url = reverse(
        "pdu-patient-visits",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": GOSH_PZ_CODE,
            "patient_id": gosh_patient.pk,
        },
    )

    assert client.get(gosh_url).status_code == HTTPStatus.OK

    ah_url = reverse(
        "pdu-patient-visits",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "patient_id": ah_patient.pk,
        },
    )
    assert client.get(ah_url).status_code == HTTPStatus.OK


@pytest.mark.django_db
def test_users_can_only_edit_patient_visits_from_their_own_pdu(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE, role=AUDIT_CENTRE_COORDINATOR
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=AUDIT_CENTRE_COORDINATOR
    ).first()

    ah_patient = create_submission_with_patient(ah_user)
    ah_visit = VisitFactory(patient=ah_patient)

    client = login_and_verify_user(client, gosh_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()

    url = reverse(
        "pdu-visit-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": GOSH_PZ_CODE,
            "patient_id": ah_patient.pk,
            "pk": ah_visit.pk,
        },
    )
    response = client.get(url)

    assert response.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.django_db
def test_users_cannot_edit_visit_from_other_pdu_by_guessing_the_pk(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE, role=AUDIT_CENTRE_COORDINATOR
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=AUDIT_CENTRE_COORDINATOR
    ).first()

    ah_patient = create_submission_with_patient(ah_user)
    ah_visit = VisitFactory(patient=ah_patient)

    gosh_patient = create_submission_with_patient(gosh_user)

    client = login_and_verify_user(client, gosh_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()

    url = reverse(
        "pdu-visit-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": GOSH_PZ_CODE,
            "patient_id": gosh_patient.pk,
            "pk": ah_visit.pk,
        },
    )
    response = client.get(url)

    assert response.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.django_db
def test_rcpch_audit_team_can_edit_visits_from_all_pdus(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    gosh_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE,
    ).first()

    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    rcpch_user = NPDAUser.objects.filter(role=RCPCH_AUDIT_TEAM).first()

    gosh_patient = create_submission_with_patient(gosh_user)
    gosh_visit = VisitFactory(patient=gosh_patient)

    ah_patient = create_submission_with_patient(ah_user)
    ah_visit = VisitFactory(patient=ah_patient)

    client = login_and_verify_user(client, rcpch_user)

    audit_period = AuditPeriod.objects.get_default_audit_period()

    gosh_url = reverse(
        "pdu-visit-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": GOSH_PZ_CODE,
            "patient_id": gosh_patient.pk,
            "pk": gosh_visit.pk,
        },
    )
    assert client.get(gosh_url).status_code == HTTPStatus.OK

    ah_url = reverse(
        "pdu-visit-update",
        kwargs={
            "audit_period": audit_period.slug,
            "pz_code": ALDER_HEY_PZ_CODE,
            "patient_id": ah_patient.pk,
            "pk": ah_visit.pk,
        },
    )
    assert client.get(ah_url).status_code == HTTPStatus.OK
