"""
is_staff always follows is_superuser: Django admin access is restricted to
superusers.
https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1565
"""

from unittest.mock import patch

import pytest

from project.constants import AUDIT_CENTRE_EDITOR
from project.npda.models import NPDAUser, VisitActivity
from project.npda.tests.factories.npda_user_factory import NPDAUserFactory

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
