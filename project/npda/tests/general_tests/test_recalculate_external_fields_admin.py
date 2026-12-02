import re
from datetime import date
from unittest.mock import patch

import pytest
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, override_settings
from django.urls import reverse

from project.constants import AUDIT_CENTRE_EDITOR
from project.npda.models import AuditPeriod
from project.npda.tests.factories.npda_user_factory import NPDAUserFactory


@pytest.fixture
def superuser():
    return NPDAUserFactory(role=AUDIT_CENTRE_EDITOR, is_superuser=True, is_staff=True)


@pytest.fixture
def audit_period():
    return AuditPeriod.objects.create(
        is_open=False,
        is_visible=True,
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
        slug="2026-2027-admin-test",
    )


@pytest.mark.django_db
@override_settings(LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA=True)
def test_admin_dashboard_links_to_recalculate_external_fields_tool(client, superuser):
    client.force_login(superuser)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 200
    assert reverse("admin:recalculate_external_fields") in response.content.decode()


@pytest.mark.django_db
@override_settings(LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA=True)
def test_recalculate_external_fields_tool_lists_audit_periods(
    client, superuser, audit_period
):
    client.force_login(superuser)

    response = client.get(reverse("admin:recalculate_external_fields"))

    assert response.status_code == 200
    content = response.content.decode()
    assert f'value="{audit_period.slug}"' in content
    assert audit_period.display_name() in content
    # An audit period must be picked: none is selected up front
    assert "Select an audit period" in content
    assert "Only fill in missing values" in content
    assert "Full rebuild" in content
    # Missing values only is the default
    assert re.search(r'<input[^>]*value="missing"[^>]*checked', content)
    assert not re.search(r'<input[^>]*value="rebuild"[^>]*checked', content)


@pytest.mark.django_db
@override_settings(LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA=True)
def test_recalculate_external_fields_tool_requires_an_audit_period(client, superuser):
    client.force_login(superuser)

    with patch("project.npda.admin.call_command") as command:
        response = client.post(
            reverse("admin:recalculate_external_fields"),
            {"action": "preview", "mode": "missing"},
        )

    assert response.status_code == 200
    assert command.call_count == 0
    assert b"This field is required" in response.content


@pytest.mark.django_db
@override_settings(LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA=True)
@pytest.mark.parametrize("mode", ["missing", "rebuild"])
def test_recalculate_external_fields_tool_previews_then_runs_command(
    client, superuser, audit_period, mode
):
    client.force_login(superuser)
    url = reverse("admin:recalculate_external_fields")
    expected = {"audit_period": audit_period.slug, "rebuild": mode == "rebuild"}

    def write_preview(*args, stdout, **kwargs):
        stdout.write("[DRY RUN] Would look up 3 patient(s)")

    with patch("project.npda.admin.call_command", side_effect=write_preview) as command:
        response = client.post(
            url,
            {"action": "preview", "audit_period": audit_period.slug, "mode": mode},
        )

    assert response.status_code == 200
    assert b"Would look up 3 patient(s)" in response.content
    assert f'name="mode" value="{mode}"'.encode() in response.content
    assert (
        f'name="audit_period" value="{audit_period.slug}"'.encode() in response.content
    )
    assert b"Recalculate" in response.content
    assert command.call_args.args == ("recalculate_external_fields",)
    assert command.call_args.kwargs["dry_run"] is True
    for key, value in expected.items():
        assert command.call_args.kwargs[key] == value

    def write_run(*args, stdout, **kwargs):
        stdout.write("Done (audit period, 3 patients).")

    with patch("project.npda.admin.call_command", side_effect=write_run) as command:
        response = client.post(
            url,
            {"action": "run", "audit_period": audit_period.slug, "mode": mode},
            follow=True,
        )

    assert response.redirect_chain[-1][0] == reverse("admin:index")
    assert "Done (audit period, 3 patients)." in [
        str(m) for m in response.context["messages"]
    ]
    assert command.call_args.args == ("recalculate_external_fields",)
    assert "dry_run" not in command.call_args.kwargs
    for key, value in expected.items():
        assert command.call_args.kwargs[key] == value


@pytest.mark.django_db
def test_recalculate_external_fields_tool_rejects_non_superuser():
    request = RequestFactory().get("/")
    request.user = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR, is_superuser=False)

    with pytest.raises(PermissionDenied):
        admin.site.recalculate_external_fields_view(request)
