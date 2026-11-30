"""
is_staff always follows is_superuser: Django admin access is restricted to
superusers.
https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1565
"""

import importlib
from unittest.mock import patch

import pytest
from django.apps import apps as django_apps

from project.constants import AUDIT_CENTRE_EDITOR, RCPCH_AUDIT_TEAM
from project.npda.models import NPDAUser, VisitActivity
from project.npda.tests.factories.npda_user_factory import NPDAUserFactory

migration = importlib.import_module(
    "project.npda.migrations.0050_sync_is_staff_with_is_superuser"
)

CHANGED_ADMIN_FLAG = 13


@pytest.mark.django_db
@pytest.mark.parametrize("is_superuser", [True, False])
def test_new_user_is_staff_follows_is_superuser(seed_groups_fixture, is_superuser):
    user = NPDAUserFactory(
        role=AUDIT_CENTRE_EDITOR,
        is_superuser=is_superuser,
        is_staff=not is_superuser,
    )

    user.refresh_from_db()
    assert user.is_staff is is_superuser


@pytest.mark.django_db
def test_setting_is_staff_alone_has_no_effect(seed_groups_fixture):
    user = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR)

    user.is_staff = True
    user.save()

    user.refresh_from_db()
    assert user.is_staff is False


@pytest.mark.django_db
@pytest.mark.parametrize("is_superuser", [True, False])
def test_changing_is_superuser_changes_is_staff(seed_groups_fixture, is_superuser):
    user = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR, is_superuser=not is_superuser)

    user.is_superuser = is_superuser
    user.save()

    user.refresh_from_db()
    assert user.is_staff is is_superuser


@pytest.mark.django_db
def test_update_fields_with_is_superuser_saves_is_staff(seed_groups_fixture):
    user = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR)

    user.is_superuser = True
    user.save(update_fields=["is_superuser"])

    user.refresh_from_db()
    assert user.is_staff is True


@pytest.mark.django_db
def test_unrelated_partial_save_leaves_flags_and_logs_nothing(seed_groups_fixture):
    user = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR)
    # Out of step, as a user saved by an earlier revision could be
    NPDAUser.objects.filter(pk=user.pk).update(is_staff=True)
    user.refresh_from_db()

    with patch("project.npda.signals._send_admin_notification") as notify:
        user.first_name = "Renamed"
        user.save(update_fields=["first_name"])

    notify.assert_not_called()
    assert user.is_staff is True
    assert not VisitActivity.objects.filter(
        npdauser=user, activity=CHANGED_ADMIN_FLAG
    ).exists()


@pytest.mark.django_db
def test_migration_syncs_existing_users_and_logs_changes(seed_groups_fixture):
    staff_only = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR)
    superuser_only = NPDAUserFactory(role=RCPCH_AUDIT_TEAM, is_superuser=True)
    in_step = NPDAUserFactory(role=AUDIT_CENTRE_EDITOR)

    # Put users out of step as they could be before save() kept the flags
    # together. update() bypasses save().
    NPDAUser.objects.filter(pk=staff_only.pk).update(is_staff=True)
    NPDAUser.objects.filter(pk=superuser_only.pk).update(is_staff=False)

    migration.sync_is_staff_with_is_superuser(django_apps, schema_editor=None)

    for user, expected in [
        (staff_only, False),
        (superuser_only, True),
        (in_step, False),
    ]:
        user.refresh_from_db()
        assert user.is_staff is expected

    logged = VisitActivity.objects.filter(
        activity=CHANGED_ADMIN_FLAG, details__contains="migration 0050"
    )
    assert set(logged.values_list("npdauser", flat=True)) == {
        staff_only.pk,
        superuser_only.pk,
    }
