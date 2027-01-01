from unittest.mock import patch

import pytest
from django.conf import settings

from project.npda.tests.conftest import (
    _MOCK_PATIENT_EXTERNAL_VALIDATION_RESULT,
    _MOCK_VISIT_EXTERNAL_VALIDATION_RESULT,
)

if "project.npda.api" not in settings.INSTALLED_APPS:
    collect_ignore_glob = ["test_*.py"]


@pytest.fixture(autouse=True)
def api_context(seed_groups_fixture, seed_users_fixture, seed_audit_periods_fixture):
    """Use synthetic records and stub all external clinical lookups."""
    with (
        patch(
            "project.npda.forms.patient_form.validate_patient_sync",
            return_value=_MOCK_PATIENT_EXTERNAL_VALIDATION_RESULT,
        ),
        patch(
            "project.npda.forms.visit_form.validate_visit_sync",
            return_value=_MOCK_VISIT_EXTERNAL_VALIDATION_RESULT,
        ),
    ):
        yield
