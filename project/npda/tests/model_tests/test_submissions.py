"""
This file contains tests for the submissions model and views.

Model classes tested:
- Only one submissions for a PDU & ODS code in the session for a given audit year/quarter should be active

View classes tested:
 -  SubmissionsListView GET request should return all submissions for the PDU & ODS code in the session for all audit years/quarters
 -  SubmissionsListView GET request should NOT return the active submissions for a PDU & ODS code not in the session for all audit years/quarters
- SubmissionsListView POST request with param "submit-data" of value "delete-data" should delete the submission for the PDU & ODS code in the session
- SubmissionsListView POST request with param "submit-data" of value "delete-data" should NOT delete the submission for a different PDU & ODS code to that in the session
- SubmissionsListView POST request with param "submit-data" of value "delete-data" should NOT delete the submission for the PDU & ODS code in the session if the submission is not active
"""

import logging
from datetime import date, timedelta

# Python imports
import pytest
from bs4 import BeautifulSoup
from django.apps import apps

# 3rd party imports
from django.urls import reverse
from django.utils import timezone

from project.constants.user import AUDIT_CENTRE_EDITOR, AUDIT_CENTRE_READER
from project.npda.general_functions import audit_period

# NPDA imports
from project.npda.models import (
    AuditPeriod,
    NPDAUser,
    Patient,
    PatientSubmission,
    Submission,
    Transfer,
)
from project.npda.tests.factories import PaediatricsDiabetesUnitFactory, PatientFactory
from project.npda.tests.utils import login_and_verify_user

logger = logging.getLogger(__name__)

ALDER_HEY_PZ_CODE = "PZ074"
ALDER_HEY_ODS_CODE = "RBS25"

GOSH_PZ_CODE = "PZ196"
GOSH_ODS_CODE = "RP401"

audit_dates = audit_period.get_audit_period_for_date(date.today())


@pytest.mark.django_db
def test_npda_user_can_create_submission(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    """Test NPDAUser can create a submission for their PDU code."""

    # Get Alder Hey user from fixture
    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    # Login as Alder Hey user

    client = login_and_verify_user(client, ah_user)

    # Get Alder Hey PDU
    pdu = PaediatricsDiabetesUnitFactory(pz_code=ALDER_HEY_PZ_CODE)

    # Create some patients
    patients = PatientFactory.create_batch(5)

    # Create a submission
    new_submission = Submission.objects.create(
        paediatric_diabetes_unit=pdu,
        audit_year=audit_dates[0].year,
        submission_date=timezone.now(),
        submission_by=ah_user,  # user is the user who is logged in. Passed in as a parameter
        submission_active=True,
    )

    # Add patients to submission
    new_submission.patients.add(*patients)

    # Check submission was created
    assert new_submission is not None
    assert new_submission in Submission.objects.all()
    # assert new_submission in ah_user.submissions.all()
    assert new_submission in pdu.pdu_submissions.all()
    assert new_submission.patients.count() == 5


@pytest.mark.django_db
def test_npda_user_cannot_submit_same_patient_twice_within_the_same_submission(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    """Test NPDAUser cannot submit the same patient twice in the same submission in the same PDU."""

    # Get Alder Hey user from fixture
    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()

    Submission.objects.all().delete()  # Clear any existing submissions

    # Login as Alder Hey user
    client = login_and_verify_user(client, ah_user)

    # Get Alder Hey PDU
    pdu = PaediatricsDiabetesUnitFactory(pz_code=ALDER_HEY_PZ_CODE)

    # Create a submission
    new_submission = Submission.objects.create(
        paediatric_diabetes_unit=pdu,
        audit_year=audit_dates[0].year,
        submission_date=timezone.now(),
        submission_by=ah_user,  # user is the user who is logged in. Passed in as a parameter
        submission_active=True,
    )

    submission_last_audit_year = Submission.objects.create(
        paediatric_diabetes_unit=pdu,
        audit_year=audit_dates[0].year - 1,
        submission_date=timezone.now(),
        submission_by=ah_user,  # user is the user who is logged in. Passed in as a parameter
        submission_active=True,
    )

    # Create a patient
    patient = PatientFactory()

    # Add patient to previous year's submission
    submission_last_audit_year.patients.add(patient)

    # Add patient to submission
    new_submission.patients.add(patient)

    # Try to add the same patient to this year's submission a second time
    new_submission.patients.add(patient)

    # Check patient was not added to submission twice
    assert new_submission.patients.count() == 1
    assert patient in new_submission.patients.all()
    assert new_submission.patients.filter(pk=patient.pk).count() == 1
    assert (  # There should be only one submission for the patient in this audit year and PDU
        Submission.objects.filter(
            audit_year=audit_dates[0].year, paediatric_diabetes_unit=pdu
        ).count()
        == 1
    )
    # This patient should be in the previous year's submission as well as this year's submission
    assert Submission.objects.filter(paediatric_diabetes_unit=pdu).count() == 2


@pytest.mark.django_db
def test_npda_user_can_submit_same_patient_twice_within_the_same_submission_in_different_pdus(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    """Test NPDAUser cannot submit the same patient twice in the same submission in different PDUs."""

    # Get Alder Hey user from fixture
    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE
    ).first()
    gos_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=GOSH_PZ_CODE
    ).first()

    # Login as Alder Hey user
    client = login_and_verify_user(client, ah_user)

    # Get Alder Hey PDU
    alderhey_pdu = PaediatricsDiabetesUnitFactory(pz_code=ALDER_HEY_PZ_CODE)
    gos_pdu = PaediatricsDiabetesUnitFactory(pz_code=GOSH_PZ_CODE)

    # Create a submission
    new_alderhey_submission = Submission.objects.create(
        paediatric_diabetes_unit=alderhey_pdu,
        audit_year=audit_dates[0].year,
        submission_date=timezone.now(),
        submission_by=ah_user,  # user is the user who is logged in. Passed in as a parameter
        submission_active=True,
    )

    new_gosh_submission = Submission.objects.create(
        paediatric_diabetes_unit=gos_pdu,
        audit_year=audit_dates[0].year,
        submission_date=timezone.now(),
        submission_by=gos_user,  # user is not logged in
        submission_active=True,
    )

    # Create a patient
    patient = PatientFactory()

    # Add patient to submission
    new_alderhey_submission.patients.add(patient)

    # Check patient was not added to submission twice
    assert new_alderhey_submission.patients.count() == 1
    assert patient in new_alderhey_submission.patients.all()
    assert new_alderhey_submission.patients.filter(pk=patient.pk).count() == 1
    assert (  # There should be only one submission for the patient in this audit year and PDU
        Submission.objects.filter(
            audit_year=audit_dates[0].year, paediatric_diabetes_unit=alderhey_pdu
        ).count()
        == 1
    )

    assert new_gosh_submission.patients.count() == 0

    # Try to add the same patient to GOSH submission
    # asset an error was raised trying this
    # with pytest.raises(Exception):
    #     new_gosh_submission.patients.add(patient)
    new_gosh_submission.patients.add(patient)

    PatientSubmission = apps.get_model(app_label="npda", model_name="PatientSubmission")
    # Check there are two submissions for the patient in this audit year
    assert (
        PatientSubmission.objects.filter(
            patient=patient, submission__submission_active=True
        ).count()
        == 2
    )

    assert new_gosh_submission.patients.count() == 1
    assert patient in new_gosh_submission.patients.all()
    assert new_gosh_submission.patients.filter(pk=patient.pk).count() == 1
    assert (  # There should be only one submission for the patient in this audit year and PDU
        Submission.objects.filter(
            audit_year=audit_dates[0].year, paediatric_diabetes_unit=gos_pdu
        ).count()
        == 1
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "action", ["delete-data", "switch-to-questionnaire", "switch-to-csv"]
)
def test_reader_cannot_change_submission(
    action, seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client
):
    reader = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=AUDIT_CENTRE_READER
    ).first()
    assert reader.has_perm("npda.view_submission")
    client = login_and_verify_user(client, reader)
    period = AuditPeriod.objects.get_default_audit_period()
    submission = Submission.objects.create(
        paediatric_diabetes_unit=PaediatricsDiabetesUnitFactory(
            pz_code=ALDER_HEY_PZ_CODE
        ),
        audit_period=period,
        audit_year=period.audit_year(),
        submission_date=period.start_date,
        submission_by=reader,
        submission_active=False,
    )
    url = reverse(
        "pdu-submissions",
        kwargs={"audit_period": period.slug, "pz_code": ALDER_HEY_PZ_CODE},
    )
    before = Submission.objects.values().get(pk=submission.pk)
    response = client.post(url, data={"submit-data": action, "audit_id": submission.pk})
    assert response.status_code == 403
    assert Submission.objects.values().get(pk=submission.pk) == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role, is_open, allowed",
    [
        (AUDIT_CENTRE_EDITOR, True, True),
        (AUDIT_CENTRE_EDITOR, False, False),
        (AUDIT_CENTRE_READER, True, False),
        (AUDIT_CENTRE_READER, False, False),
    ],
)
def test_patients_copied_from_previous_questionnaire_submission(
    role,
    is_open,
    allowed,
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
):
    ah_user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=role
    ).first()

    assert ah_user.has_perm("npda.view_submission")
    client = login_and_verify_user(client, ah_user)

    pdu = PaediatricsDiabetesUnitFactory(pz_code=ALDER_HEY_PZ_CODE)

    next_audit_period = AuditPeriod.objects.get(start_date__year=2025)
    next_audit_period.is_open = is_open
    next_audit_period.is_visible = True
    next_audit_period.save()
    previous_audit_period = next_audit_period.previous_audit_period()

    previous_submission = Submission.objects.create(
        paediatric_diabetes_unit=pdu,
        audit_year=previous_audit_period.audit_year(),
        audit_period=previous_audit_period,
        submission_date=previous_audit_period.end_date - timedelta(days=1),
        submission_by=ah_user,
        submission_active=True,
    )

    # Patient 1: Normal patient (should be copied)
    patient_1 = PatientFactory()
    previous_submission.patients.add(patient_1)

    # Patient 2: Patient with left service (should NOT be copied)
    patient_2 = PatientFactory(transfer=None)
    previous_submission.patients.add(patient_2)
    Transfer.objects.create(
        patient=patient_2,
        paediatric_diabetes_unit=pdu,
        date_leaving_service=previous_audit_period.end_date - timedelta(days=1),
        reason_leaving_service=1,  # Transitioned to adult diabetes service
    )

    # Patient 3: Patient with death date (should NOT be copied)
    patient_3 = PatientFactory(
        transfer=None, death_date=previous_audit_period.end_date - timedelta(days=1)
    )
    previous_submission.patients.add(patient_3)
    Transfer.objects.create(
        patient=patient_3,
        paediatric_diabetes_unit=pdu,
    )

    assert previous_submission.patients.count() == 3

    url = reverse(
        "pdu-submissions",
        kwargs={"audit_period": next_audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
    )

    page = client.get(
        reverse(
            "pdu-patients",
            kwargs={
                "audit_period": next_audit_period.slug,
                "pz_code": ALDER_HEY_PZ_CODE,
            },
        )
    )
    assert page.status_code == 200
    html = BeautifulSoup(page.content, "html.parser")
    labels = ["Upload CSV", "Start from scratch", "Copy patients and start"]
    if allowed:
        for label in labels[:2]:
            assert html.find("a", string=label, href=True)
        assert html.find("input", value=labels[2], disabled=False)
    else:
        for label in labels:
            button = html.find("button", string=label, disabled=True)
            assert button and not html.find("a", string=label)
            description = html.find(id=button["aria-describedby"]).get_text(strip=True)
            assert ("Your role" if is_open else "period is closed") in description
            assert button.parent["title"] == description

    models = (Submission, Patient, Transfer, PatientSubmission)
    before = [model.objects.count() for model in models]
    response = client.post(url, data={"submit-data": "start-questionnaire-submission"})

    if not allowed:
        assert response.status_code == 403
        assert [model.objects.count() for model in models] == before
        return

    assert response.status_code == 302

    next_submission = Submission.objects.filter(
        audit_period=next_audit_period,
        paediatric_diabetes_unit=pdu,
        submission_active=True,
    ).first()

    assert next_submission is not None

    # Verify that ONLY patient_1 (the normal patient without leaving/death data) was copied
    assert next_submission.patients.count() == 1  # patient_1
    assert next_submission.patients.filter(nhs_number=patient_1.nhs_number).exists()
    assert not next_submission.patients.filter(nhs_number=patient_2.nhs_number).exists()
    assert not next_submission.patients.filter(nhs_number=patient_3.nhs_number).exists()
