import pytest
from django.apps import apps
from django.core.management import get_commands
from django.urls import Resolver404, resolve


def test_prototype_is_absent_from_normal_settings(settings):
    if settings.ROOT_URLCONF != "project.urls":
        pytest.skip("Checks the normal application configuration")
    assert not apps.is_installed("project.npda.api")
    assert not apps.is_installed("oauth2_provider")
    assert not {"oauth_token", "renew_oauth_token"}.intersection(get_commands())
    for url in (
        "/api/v1/patients/",
        "/api/v1/2026-2027/patients/",
        "/api/v1/schema/",
        "/o/token/",
    ):
        with pytest.raises(Resolver404):
            resolve(url)
