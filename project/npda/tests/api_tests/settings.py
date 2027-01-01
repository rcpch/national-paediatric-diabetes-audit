"""Only the isolated supplier prototype tests load the API and OAuth tables."""

from project.settings import *  # noqa: F403
from project.settings import DATABASES, INSTALLED_APPS

if DATABASES["default"]["HOST"] != "postgis":
    raise RuntimeError("Use the disposable Compose database for the API tests.")
DATABASES = {"default": {**DATABASES["default"], "TEST": {"NAME": "test_npda_api"}}}

INSTALLED_APPS = [
    *INSTALLED_APPS,
    "rest_framework",
    "oauth2_provider",
    "project.npda.api",
]
ROOT_URLCONF = "project.npda.tests.api_tests.urls"
OAUTH2_PROVIDER_ACCESS_TOKEN_MODEL = "oauth2_provider.AccessToken"
OAUTH2_PROVIDER = {
    "SCOPES": {
        "patient:read": "Read synthetic records",
        "patient:write": "Write synthetic records",
    }
}
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}
