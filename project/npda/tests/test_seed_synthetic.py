from datetime import date
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from project.constants import RCPCH_AUDIT_TEAM
from project.npda.models import Patient, Submission, Transfer, Visit
from project.npda.tests.factories.npda_user_factory import NPDAUserFactory


@pytest.mark.parametrize("reason", ["debug_off", "azure", "remote_database"])
def test_seed_rejects_non_local_database(reason, settings, monkeypatch):
    settings.DEBUG = reason != "debug_off"
    if reason == "azure":
        monkeypatch.setenv("CONTAINER_APP_NAME", "test")
    if reason == "remote_database":
        monkeypatch.setitem(connection.settings_dict, "HOST", "db.example.org")
    with pytest.raises(CommandError, match="local debug"):
        call_command("seed_synthetic")


@pytest.mark.django_db
def test_synthetic_submissions(seed_audit_periods_fixture, settings, monkeypatch):
    settings.DEBUG = True
    monkeypatch.delenv("CONTAINER_APP_NAME", raising=False)
    monkeypatch.setitem(connection.settings_dict, "HOST", "postgis")
    admin = NPDAUserFactory(
        role=RCPCH_AUDIT_TEAM,
        is_superuser=True,
        organisation_employers=["PZ999", "PZ251", "PZ252"],
    )
    settings.LOCAL_DEV_ADMIN_EMAIL = admin.email
    output = StringIO()
    with patch(
        "project.npda.management.commands.seed_synthetic.timezone.localdate",
        return_value=date(2026, 12, 22),
    ):
        call_command("seed_synthetic", "--dry-run", stdout=output)
        assert "Would create PZ999" in output.getvalue()
        assert not Submission.objects.exists()
        assert not Patient.objects.exists()
        call_command("seed_synthetic")
        original = set(Submission.objects.values_list("pk", flat=True))
        assert len(original) == 6
        old = Submission.objects.first()
        old.submission_active = False
        old.save()
        call_command("seed_synthetic")
        assert set(Submission.objects.values_list("pk", flat=True)) == original
        old.refresh_from_db()
        assert not old.submission_active
    assert (
        Patient.objects.filter(
            location_wgs84__isnull=False, location_bng__isnull=False
        ).count()
        == 200
    )
    assert Transfer.objects.count() == 200
    assert Visit.objects.count() == 1000
    for submission in Submission.objects.all():
        patients = submission.patients.all()
        assert (
            patients.count()
            == {"PZ999": 56, "PZ251": 28, "PZ252": 16}[
                submission.paediatric_diabetes_unit.pz_code
            ]
        )
        assert not patients.exclude(
            paediatric_diabetes_units__paediatric_diabetes_unit=submission.paediatric_diabetes_unit
        ).exists()
        assert set(
            patients.values_list("index_of_multiple_deprivation_quintile", flat=True)
        ) == {1, 2, 3, 4, 5}
        period = submission.audit_period
        visits = Visit.objects.filter(patient__in=patients)
        assert not visits.exclude(
            visit_date__range=(period.start_date, period.end_date)
        ).exists()
        if period.get_dataset_year() == 2026:
            assert visits.filter(insulin_regimen__isnull=False).exists()
            assert not visits.filter(treatment__isnull=False).exists()
        else:
            assert visits.filter(treatment__isnull=False).exists()
