import gzip
from unittest.mock import Mock, patch

import httpx
import pytest
from django.core.cache import caches
from django.urls import reverse

from project.constants import RCPCH_AUDIT_TEAM
from project.npda.models import AuditPeriod, NPDAUser
from project.npda.tests.constants_for_tests import ALDER_HEY_PZ_CODE
from project.npda.tests.utils import login_and_verify_user
from project.npda.views import map_tiles

pytestmark = pytest.mark.django_db
PATH = "/public.uk_master_2021_z11_14/11/1000/700.pbf"
BASE = "https://tiles.example.org/deprivation/v2/tiles"


@pytest.fixture(autouse=True)
def upstream(
    seed_groups_fixture,
    seed_users_fixture,
    seed_audit_periods_fixture,
    settings,
    monkeypatch,
):
    settings.LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA = False
    settings.RCPCH_CENSUS_PLATFORM_TOKEN = "server-only"
    settings.RCPCH_DEPRIVATION_TILES_URL = BASE + "/"
    caches["map_tiles"].clear()
    handler = Mock(
        return_value=httpx.Response(
            200,
            headers={
                "Content-Type": "application/x-protobuf",
                "Set-Cookie": "upstream=private",
            },
            content=b"vector data",
        )
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(map_tiles, "_client", lambda: http)
        yield handler
    caches["map_tiles"].clear()


@pytest.fixture
def user():
    return NPDAUser.objects.filter(role=RCPCH_AUDIT_TEAM).first()


def test_tile_proxy_and_cache(client, user, upstream):
    login_and_verify_user(client, user)
    url = reverse("map-tiles") + PATH
    with patch.object(map_tiles.logger, "info") as log:
        first = client.get(
            url, HTTP_AUTHORIZATION="private", HTTP_SUBSCRIPTION_KEY="browser"
        )
        second = client.get(url)
    assert [c.args[1] for c in log.call_args_list] == ["miss", "hit"]
    assert "server-only" not in str(log.call_args_list)
    for response in (first, second):
        assert response.status_code == 200
        assert response.content == b"vector data"
        assert response["Content-Type"] == map_tiles.TILE_TYPE
        assert response["Cache-Control"] == "private, max-age=3600"
        assert "upstream" not in response.cookies
        assert "server-only" not in str(response.headers)
    upstream.assert_called_once()
    request = upstream.call_args.args[0]
    assert str(request.url) == BASE + PATH
    assert request.headers["Subscription-Key"] == "server-only"
    assert "Cookie" not in request.headers
    assert "Authorization" not in request.headers

    client.logout()
    assert client.get(url).status_code == 302
    client.force_login(user)
    assert client.get(url).status_code == 302
    upstream.assert_called_once()


@pytest.mark.parametrize(
    "path",
    [
        "/public.uk_master_2011_z0_4/0/0/0.pbf",
        "/public.la_tiles_z5_7/5/31/0.pbf",
        "/public.nhser_tiles_2021_z8_10/9/0/0.pbf",
        "/public.icb_tiles_2023_z11_14/14/16383/0.pbf",
        "/public.lhb_tiles_2022_z5_7/6/0/0.pbf",
    ],
)
@pytest.mark.parametrize("status", [200, 204])
def test_empty_tiles(client, user, upstream, path, status):
    login_and_verify_user(client, user)
    upstream.return_value = httpx.Response(status)
    url = reverse("map-tiles") + path
    assert client.get(url).status_code == client.get(url).status_code == 204
    upstream.assert_called_once()


def test_reject_invalid_requests(client, user, upstream, settings):
    login_and_verify_user(client, user)
    base = reverse("map-tiles")
    for path in [
        "",
        PATH + "?extra=1",
        PATH.replace("uk_master", "other"),
        PATH.replace("/11/", "/15/"),
        PATH.replace("/1000/", "/2048/"),
        PATH.replace("/700.", "/2048."),
        PATH.replace("/700.", "/-1."),
    ]:
        assert client.get(base + path).status_code == 404
    assert client.post(base + PATH).status_code == 405
    settings.RCPCH_DEPRIVATION_TILES_URL = "http://tiles.example.org"
    assert client.get(base + PATH).status_code == 503
    settings.RCPCH_DEPRIVATION_TILES_URL = BASE
    settings.RCPCH_CENSUS_PLATFORM_TOKEN = ""
    assert client.get(base + PATH).status_code == 503
    upstream.assert_not_called()


def test_upstream_failures_are_not_forwarded_or_cached(client, user, upstream):
    login_and_verify_user(client, user)
    upstream.side_effect = [
        httpx.Response(302, headers={"Location": "https://other.example.org"}),
        httpx.Response(403, content=b"server-only"),
        httpx.Response(200, text="unexpected HTML"),
        httpx.Response(200, content=b"untyped data"),
        httpx.Response(
            200,
            headers={"Content-Type": map_tiles.TILE_TYPE},
            content=b"x" * (map_tiles.MAX_TILE_BYTES + 1),
        ),
        httpx.ReadTimeout("server-only"),
        httpx.ConnectError("server-only"),
    ]
    for status in [502, 502, 502, 502, 502, 504, 502]:
        response = client.get(reverse("map-tiles") + PATH)
        assert response.status_code == status
        assert response.content == b""
        assert response["Cache-Control"] == "no-store"
        assert "Location" not in response


def test_gzip_tile(client, user, upstream):
    login_and_verify_user(client, user)
    data = b"test data" * 500_000
    upstream.return_value = httpx.Response(
        200,
        headers={"Content-Type": map_tiles.TILE_TYPE, "Content-Encoding": "gzip"},
        stream=httpx.ByteStream(gzip.compress(data)),
    )
    url = reverse("map-tiles") + PATH
    response = client.get(url, HTTP_ACCEPT_ENCODING="gzip, deflate, br")
    assert "Accept-Encoding" in response["Vary"]
    assert response["Content-Encoding"] == "gzip"
    assert gzip.decompress(response.content) == data
    assert client.get(url).content == data
    assert client.get(url, HTTP_ACCEPT_ENCODING="gzip;q=0").content == data
    upstream.assert_called_once()


def test_submissions_map_uses_proxy(client, user):
    login_and_verify_user(client, user)
    url = reverse(
        "pdu-submissions",
        kwargs={
            "audit_period": AuditPeriod.objects.get_default_audit_period().slug,
            "pz_code": ALDER_HEY_PZ_CODE,
        },
    )
    with patch(
        "project.npda.views.submissions.all_pdus_t1dm_bubble_map_data",
        return_value=[{}],
    ):
        response = client.get(url)
    assert response.status_code == 200
    assert b'data-tiles-base-url="/map-tiles"' in response.content
    assert b"Subscription-Key" not in response.content
    assert b"server-only" not in response.content
    assert "RCPCH_CENSUS_PLATFORM_TOKEN" not in response.context
