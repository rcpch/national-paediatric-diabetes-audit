import runpy
from unittest.mock import Mock

import pytest
from django.core.exceptions import ImproperlyConfigured

from project import settings


@pytest.fixture
def load_settings(monkeypatch):
    # Evaluate the actual startup configuration without reloading Django's
    # settings in place or filling missing values from the developer's .env.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args: None)
    for name in (
        "DEBUG",
        "RUN_MAIN",
        "ENABLE_SILK",
        "LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA",
        "CONTAINER_APP_NAME",
    ):
        monkeypatch.delenv(name, raising=False)

    def load(**environment):
        for name, value in environment.items():
            monkeypatch.setenv(name, value)
        return runpy.run_path(settings.__file__, run_name="project.test_settings")

    return load


def test_silk_disabled_by_default(load_settings):
    config = load_settings()
    assert not config["ENABLE_SILK"]
    assert "silk.middleware.SilkyMiddleware" not in config["MIDDLEWARE"]


@pytest.mark.parametrize(
    "environment", [{}, {"DEBUG": "True", "CONTAINER_APP_NAME": "app"}]
)
def test_silk_requires_local_debug(load_settings, environment):
    with pytest.raises(ImproperlyConfigured, match="ENABLE_SILK"):
        load_settings(ENABLE_SILK="True", **environment)


def test_local_silk_privacy(load_settings, rf):
    config = load_settings(DEBUG="True", ENABLE_SILK="True")
    assert "silk.middleware.SilkyMiddleware" in config["MIDDLEWARE"]
    assert config["SILKY_MAX_REQUEST_BODY_SIZE"] == 0
    assert config["SILKY_MAX_RESPONSE_BODY_SIZE"] == 0
    intercept = config["SILKY_INTERCEPT_FUNC"]
    request = rf.get("/period/example")
    request.user = Mock(is_authenticated=True, is_superuser=True)
    assert intercept(request)
    request.user.is_verified.return_value = False
    assert not config["SILKY_PERMISSIONS"](request.user)
    request.user.is_verified.return_value = True
    assert config["SILKY_PERMISSIONS"](request.user)
    request.user.is_superuser = False
    assert not config["SILKY_PERMISSIONS"](request.user)
    request.user.is_authenticated = False
    assert not intercept(request)
    request.user.is_authenticated = True
    request.META["CONTENT_LENGTH"] = "1"
    assert not intercept(request)
    request.META["CONTENT_LENGTH"] = "0"
    request.method = "POST"
    assert not intercept(request)


@pytest.mark.parametrize(
    "environment",
    [{}, {"DEBUG": "False"}, {"DEBUG": "True", "CONTAINER_APP_NAME": "test-app"}],
)
def test_rejects_local_auth_bypass_outside_local_debug(load_settings, environment):
    with pytest.raises(ImproperlyConfigured, match="LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA"):
        load_settings(LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA="True", **environment)


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"DEBUG": "True"},
        {"CONTAINER_APP_NAME": "test-app", "LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA": "False"},
    ],
)
def test_auth_checks_remain_enabled_by_default(load_settings, environment):
    config = load_settings(**environment)
    assert config["LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA"] is False
    assert not config.get("CAPTCHA_TEST_MODE", False)


def test_local_debug_can_explicitly_enable_test_mode(load_settings):
    config = load_settings(DEBUG="True", LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA="True")
    assert config["LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA"] is True
    assert config["CAPTCHA_TEST_MODE"] is True
