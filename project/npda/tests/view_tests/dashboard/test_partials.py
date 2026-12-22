"""Tests for the unit report view"""

# Python imports
import json
from http import HTTPStatus
from unittest.mock import patch

import pytest
from dateutil.relativedelta import relativedelta

# 3rd party imports
from django.contrib.gis.geos import Point
from django.core.serializers.json import DjangoJSONEncoder
from django.urls import reverse

from project.constants.diabetes_types import DIABETES_TYPES
from project.constants.hospital_admission_reasons import HOSPITAL_ADMISSION_REASONS_2021
from project.constants.leave_pdu_reasons import LEAVE_PDU_REASONS

# E12 imports
from project.npda.models import NPDAUser
from project.npda.models.audit_period import AuditPeriod
from project.npda.models.submission import Submission
from project.npda.tests.constants_for_tests import ALDER_HEY_PZ_CODE
from project.npda.tests.factories import test_user_audit_centre_editor_data
from project.npda.tests.factories.patient_factory import PatientFactory
from project.npda.tests.factories.visit_factory import VisitFactory
from project.npda.tests.utils import login_and_verify_user
from project.npda.views.dashboard.partials import _map_initial_nation_for_organisation


def setup(audit_period, patient_args):
    user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE,
        role=test_user_audit_centre_editor_data.role,
    ).first()

    date_of_birth = audit_period.start_date - relativedelta(years=11, days=2)

    patient = PatientFactory(
        nhs_number="4444444444",
        diabetes_type=DIABETES_TYPES[0][0],  # T1DM
        date_of_birth=date_of_birth,
        **patient_args,
    )

    submission = Submission.objects.create(
        paediatric_diabetes_unit=user.organisation_employers.first(),
        audit_period=audit_period,
        audit_year=audit_period.start_date.year,
        submission_date=audit_period.start_date,
        submission_by=user,
        submission_active=True,
    )
    submission.patients.add(patient)

    return user, patient


# https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1156
@pytest.mark.django_db
def test_count_of_patients_transitioning_to_adult_care_does_not_include_other_transfers(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client
):
    audit_period = AuditPeriod.objects.get_default_audit_period()

    user, patient = setup(
        audit_period,
        patient_args={
            "diagnosis_date": audit_period.start_date
            - relativedelta(days=2),  # complete year of care
            "transfer__date_leaving_service": audit_period.start_date
            + relativedelta(days=2),
            "transfer__reason_leaving_service": LEAVE_PDU_REASONS[1][
                0
            ],  # Moved out of area
        },
    )

    # Need a visit in the audit period to be eligible
    VisitFactory(
        patient=patient,
        visit_date=audit_period.start_date + relativedelta(days=10),
        hba1c=60,  # 60 mmol/mol
        hba1c_date=audit_period.start_date + relativedelta(days=10),
    )

    client = login_and_verify_user(client, user)

    response = client.get(
        reverse(
            "pdu-get-transitioned-to-adult-service-partial",
            kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
        )
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["number"] == 0


# https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1203
@pytest.mark.django_db
def test_count_of_patients_transitioning_to_adult_care_includes_patients_without_visits(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client
):
    audit_period = AuditPeriod.objects.get_default_audit_period()

    user, _ = setup(
        audit_period,
        patient_args={
            "diagnosis_date": audit_period.start_date
            - relativedelta(days=2),  # complete year of care
            "transfer__date_leaving_service": audit_period.start_date
            + relativedelta(days=2),
            "transfer__reason_leaving_service": LEAVE_PDU_REASONS[0][
                0
            ],  # Transitioned to adult diabetes service
        },
    )

    # Deliberately no visit (to cover https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1203)

    client = login_and_verify_user(client, user)

    response = client.get(
        reverse(
            "pdu-get-transitioned-to-adult-service-partial",
            kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
        )
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["number"] == 1


@pytest.mark.django_db
def test_new_diagnoses_includes_patients_without_visits(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client
):
    audit_period = AuditPeriod.objects.get_default_audit_period()

    user, _ = setup(
        audit_period,
        patient_args={
            "diagnosis_date": audit_period.start_date
            + relativedelta(days=2),  # incomplete year of care
        },
    )

    # Deliberately no visit (to cover https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1203)

    client = login_and_verify_user(client, user)

    response = client.get(
        reverse(
            "pdu-get-new-diagnoses-partial",
            kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
        )
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["number"] == 1


@pytest.mark.django_db
def test_moved_out_of_area_includes_patients_without_visits(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client
):
    audit_period = AuditPeriod.objects.get_default_audit_period()

    user, _ = setup(
        audit_period,
        patient_args={
            "diagnosis_date": audit_period.start_date
            - relativedelta(days=2),  # complete year of care
            "transfer__date_leaving_service": audit_period.start_date
            + relativedelta(days=2),
            "transfer__reason_leaving_service": LEAVE_PDU_REASONS[1][
                0
            ],  # Moved out of area
        },
    )

    # Deliberately no visit (to cover https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1203)

    client = login_and_verify_user(client, user)

    response = client.get(
        reverse(
            "pdu-get-moved-out-of-area-partial",
            kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
        )
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["number"] == 1


@pytest.mark.django_db
def test_new_admissions_partial_splits_by_diagnosis_relationship(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client
):
    """The Hospital Admissions panel shows the two admission totals from
    count_admissions_by_diagnosis_relationship: admissions outside the
    +/- 10 day diagnosis window, and DKA admissions within it.
    """
    audit_period = AuditPeriod.objects.get_default_audit_period()
    start = audit_period.start_date

    user, patient = setup(
        audit_period,
        patient_args={
            # Diagnosed 200 days before the audit period: admissions within
            # the audit period are outside the +/- 10 day diagnosis window
            "diagnosis_date": start - relativedelta(days=200),
        },
    )

    # Two admissions for the same patient: the panel shows admission totals
    for admission_date in (
        start + relativedelta(days=50),
        start + relativedelta(days=100),
    ):
        VisitFactory(
            patient=patient,
            visit_date=admission_date,
            hospital_admission_date=admission_date,
            hospital_discharge_date=admission_date + relativedelta(days=3),
            hospital_admission_reason=HOSPITAL_ADMISSION_REASONS_2021[0][0],
        )

    client = login_and_verify_user(client, user)

    response = client.get(
        reverse(
            "pdu-get-new-admissions-partial",
            kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
        )
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["n_admissions_outside_dx"] == 2
    assert response.context["n_dka_admissions_at_dx"] == 0
    assert b"unrelated to dx" in response.content
    assert b"DKA at dx" in response.content


@pytest.mark.django_db
def test_map_chart_partial_payload_is_valid_json_when_imd_quintile_missing(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    client,
    settings,
):
    """The map payload must stay valid JSON when some patients have an IMD
    quintile and others do not.

    pandas upcasts the nullable integer column to float64 as soon as one
    patient has a quintile and another has None, turning None into NaN.
    json_script would then emit a bare `NaN` token, which is invalid JSON and
    crashes JSON.parse in the browser, taking the whole map down.
    """
    settings.RCPCH_CENSUS_PLATFORM_TOKEN = "server-only"
    audit_period = AuditPeriod.objects.get_default_audit_period()

    user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE,
        role=test_user_audit_centre_editor_data.role,
    ).first()
    pdu = user.organisation_employers.first()
    pdu.lead_organisation_geocoordinates = Point(-2.9003, 53.4152)
    pdu.save()

    # One patient with a quintile, one without - the mix that triggers the
    # pandas float64 upcast (a column of all-None stays object dtype)
    patient_with_imd = PatientFactory(
        index_of_multiple_deprivation_quintile=4,
        location_wgs84=Point(-0.127014, 51.529985, srid=4326),
    )
    patient_without_imd = PatientFactory(
        index_of_multiple_deprivation_quintile=None,
        location_wgs84=Point(-0.3, 51.4, srid=4326),
    )

    submission = Submission.objects.create(
        paediatric_diabetes_unit=pdu,
        audit_period=audit_period,
        audit_year=audit_period.start_date.year,
        submission_date=audit_period.start_date,
        submission_by=user,
        submission_active=True,
    )
    submission.patients.add(patient_with_imd)
    submission.patients.add(patient_without_imd)

    client = login_and_verify_user(client, user)

    with patch(
        "project.npda.views.dashboard.partials.fetch_organisation_by_ods_code",
        return_value={"longitude": -2.9003, "latitude": 53.4152, "country": "England"},
    ):
        response = client.get(
            reverse(
                "pdu-get-map-chart-partial",
                kwargs={
                    "audit_period": audit_period.slug,
                    "pz_code": ALDER_HEY_PZ_CODE,
                },
            ),
            HTTP_HX_REQUEST="true",
        )

    assert response.status_code == HTTPStatus.OK

    assert b'data-tiles-base-url="/map-tiles"' in response.content
    assert b"server-only" not in response.content
    assert b"data-tiles-api-key" not in response.content
    assert "RCPCH_CENSUS_PLATFORM_TOKEN" not in response.context

    # The bug: the rendered payload contained a bare NaN token
    assert b"NaN" not in response.content

    map_payload = response.context["map_payload"]
    patients_by_id = {patient["id"]: patient for patient in map_payload["patients"]}
    assert len(patients_by_id) == 2

    imd_with = patients_by_id[patient_with_imd.pk]["imd_quintile"]
    imd_without = patients_by_id[patient_without_imd.pk]["imd_quintile"]
    assert imd_with == 4
    assert isinstance(imd_with, int)
    assert imd_without is None

    # json_script must emit strict JSON: reject NaN/Infinity tokens the same
    # way the browser's JSON.parse does
    def _reject_json_constant(value):
        raise ValueError(f"Invalid JSON constant in map payload: {value}")

    serialized = json.dumps(map_payload, cls=DjangoJSONEncoder)
    json.loads(serialized, parse_constant=_reject_json_constant)


@pytest.mark.parametrize(
    "route",
    [
        pytest.param("pdu-get-new-diagnoses-partial"),
        pytest.param("pdu-get-transitioned-to-adult-service-partial"),
        pytest.param("pdu-get-moved-out-of-area-partial"),
    ],
)
@pytest.mark.django_db
def test_partials_before_submission(
    seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture, client, route
):
    user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE,
        role=test_user_audit_centre_editor_data.role,
    ).first()

    audit_period = AuditPeriod.objects.get_default_audit_period()

    client = login_and_verify_user(client, user)

    response = client.get(
        reverse(
            route,
            kwargs={"audit_period": audit_period.slug, "pz_code": ALDER_HEY_PZ_CODE},
        )
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["number"] == 0


@pytest.mark.parametrize(
    ("organisation", "expected_nation"),
    [
        pytest.param({"country": "England"}, "england", id="england-country"),
        pytest.param(
            {"country": "Northern Ireland"},
            "northern_ireland",
            id="northern-ireland-country",
        ),
        pytest.param(
            {"country": "Jersey"},
            "channel_islands",
            id="jersey-country",
        ),
        pytest.param(
            {"country": "Isle of Man"},
            "channel_islands",
            id="isle-of-man-country",
        ),
        pytest.param(
            {"country": "isle_of_man"},
            "channel_islands",
            id="isle-of-man-underscore",
        ),
        pytest.param(
            {"country_name": "Channel Islands"},
            "channel_islands",
            id="channel-islands-country-name",
        ),
        pytest.param({"nation": "Wales"}, "wales", id="wales-nation-fallback"),
        pytest.param({}, "all", id="missing-country-default-all"),
    ],
)
def test_map_initial_nation_for_organisation(organisation, expected_nation):
    assert _map_initial_nation_for_organisation(organisation) == expected_nation
