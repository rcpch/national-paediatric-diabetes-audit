import runpy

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
        "LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA",
        "CONTAINER_APP_NAME",
    ):
        monkeypatch.delenv(name, raising=False)

    def load(**environment):
        for name, value in environment.items():
            monkeypatch.setenv(name, value)
        return runpy.run_path(settings.__file__, run_name="project.test_settings")

    return load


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
