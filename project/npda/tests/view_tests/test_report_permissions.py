from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth.models import Permission
from django.urls import reverse
from openpyxl import load_workbook

from project.constants.user import (
    AUDIT_CENTRE_COORDINATOR,
    AUDIT_CENTRE_EDITOR,
    AUDIT_CENTRE_READER,
    RCPCH_AUDIT_TEAM,
)
from project.npda.models import AuditPeriod, NPDAUser
from project.npda.tests.constants_for_tests import ALDER_HEY_PZ_CODE
from project.npda.tests.utils import login_and_verify_user

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures(
        "seed_groups_fixture", "seed_users_fixture", "seed_audit_periods_fixture"
    ),
]


@pytest.fixture
def report_urls():
    kwargs = {
        "audit_period": AuditPeriod.objects.get_default_audit_period().slug,
        "pz_code": ALDER_HEY_PZ_CODE,
    }
    return [
        reverse(name, kwargs=kwargs)
        for name in (
            "pdu-patient-report",
            "pdu-patient-table-partial",
            "pdu-patient-report-download",
        )
    ]


def staff_user(role):
    return NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=role, is_superuser=False
    ).first()


@pytest.mark.parametrize(
    "role, can_export",
    [
        (AUDIT_CENTRE_READER, False),
        (AUDIT_CENTRE_EDITOR, True),
        (AUDIT_CENTRE_COORDINATOR, True),
        (RCPCH_AUDIT_TEAM, True),
    ],
)
def test_report_access_by_role(client, report_urls, role, can_export):
    client = login_and_verify_user(client, staff_user(role))
    report, partial, download = report_urls
    page = client.get(report)
    assert page.status_code == 200
    assert client.get(partial, HTTP_HX_REQUEST="true").status_code == 200
    html = BeautifulSoup(page.content, "html.parser")
    form = html.find("form", action=download)
    response = client.post(download)
    if can_export:
        assert form is not None
        assert response.status_code == 200
        assert "attachment" in response["Content-Disposition"]
        assert load_workbook(BytesIO(response.content)).sheetnames
    else:
        assert response.status_code == 403
        assert "Content-Disposition" not in response
        assert form is None
        button = html.find("button", string="Download all as Excel", disabled=True)
        assert "Your role" in html.find(id=button["aria-describedby"]).get_text()


def test_download_permission_alone_does_not_grant_patient_access(client, report_urls):
    user = staff_user(AUDIT_CENTRE_EDITOR)
    user.groups.clear()
    user.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label="npda", codename="can_download_csv"
        )
    )
    assert user.has_perm("npda.can_download_csv")
    assert not user.has_perm("npda.view_patient")
    client = login_and_verify_user(client, user)
    report, partial, download = report_urls
    assert client.get(report).status_code == 403
    assert client.get(partial, HTTP_HX_REQUEST="true").status_code == 403
    assert client.post(download).status_code == 403
