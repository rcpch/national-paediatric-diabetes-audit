"""Authenticated proxy for the public geography used by @rcpch/imd-map."""

import gzip
import logging
from functools import lru_cache
from time import monotonic
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.cache import caches
from django.http import Http404, HttpResponse
from django.views.decorators.http import require_GET
from django.views.decorators.vary import vary_on_headers

from .decorators import login_and_otp_required

logger = logging.getLogger(__name__)

# The library selects layers by display zoom. The requested tile zoom can
# differ at fractional zooms, so validate the two independently.
LAYERS = {
    f"public.{dataset}_{tier}"
    for dataset in (
        "uk_master_2011",
        "uk_master_2021",
        "la_tiles",
        "nhser_tiles_2021",
        "icb_tiles_2023",
        "lhb_tiles_2022",
    )
    for tier in ("z0_4", "z5_7", "z8_10", "z11_14")
}
TILE_TYPE = "application/vnd.mapbox-vector-tile"
TILE_TYPES = {
    TILE_TYPE,
    "application/x-protobuf",
    "application/octet-stream",
    "application/protobuf",
}
# A national overview tile at zoom 5 measured 4.25 MB before compression.
MAX_TILE_BYTES = 8 * 1024 * 1024
MAX_CACHE_BYTES = 2 * 1024 * 1024


@lru_cache(maxsize=1)
def _client():
    # Reuse connections within each WSGI worker. Send explicitly constructed
    # requests so cookies from an earlier response cannot be replayed.
    return httpx.Client(timeout=httpx.Timeout(12, connect=2), follow_redirects=False)


def _fetch_tile(url, token):
    upstream = httpx.Request(
        "GET",
        url,
        headers={
            "Subscription-Key": token,
            "Accept-Encoding": "gzip",
        },
    )
    response = _client().send(upstream, stream=True)
    try:
        if response.status_code == 204:
            return b""
        media_type = (
            response.headers.get("content-type", "").split(";")[0].strip().lower()
        )
        if response.status_code != 200:
            raise httpx.ProtocolError("Unexpected tile response")
        # The tile service also returns empty 200s without a Content-Type
        # outside the mapped area. Only accept a missing type for empty data.
        data = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            if chunk and media_type not in TILE_TYPES:
                raise httpx.ProtocolError("Unexpected tile type")
            if len(data) + len(chunk) > MAX_TILE_BYTES:
                raise httpx.ProtocolError("Tile too large")
            data.extend(chunk)
        return bytes(data)
    finally:
        response.close()


@login_and_otp_required()
@require_GET
@vary_on_headers("Accept-Encoding")
def map_tile(request, layer=None, z=None, x=None, y=None):
    if layer not in LAYERS or request.META.get("QUERY_STRING"):
        raise Http404
    z, x, y = int(z), int(x), int(y)
    if z > 14 or x >= 2**z or y >= 2**z:
        raise Http404

    base = (settings.RCPCH_DEPRIVATION_TILES_URL or "").rstrip("/")
    token = settings.RCPCH_CENSUS_PLATFORM_TOKEN
    if not token or urlsplit(base).scheme != "https":
        return HttpResponse(status=503, headers={"Cache-Control": "no-store"})

    started = monotonic()
    url = f"{base}/{layer}/{z}/{x}/{y}.pbf"
    cache = caches["map_tiles"]
    cached = cache.get(url)
    outcome = "hit" if cached is not None else "miss"
    size = 0
    try:
        if cached is None:
            data = _fetch_tile(url, token)
            size = len(data)
            compressed = gzip.compress(data, compresslevel=1, mtime=0) if size else b""
            if len(compressed) <= MAX_CACHE_BYTES:
                cache.set(url, (compressed, size))
        else:
            compressed, size = cached

        encodings = request.headers.get("Accept-Encoding", "").lower().split(",")
        if size and "gzip" in {value.strip() for value in encodings}:
            response = HttpResponse(compressed, content_type=TILE_TYPE)
            response["Content-Encoding"] = "gzip"
        elif size:
            response = HttpResponse(gzip.decompress(compressed), content_type=TILE_TYPE)
        else:
            response = HttpResponse(status=204)
        response["Cache-Control"] = "private, max-age=3600"
    except httpx.TimeoutException:
        response = HttpResponse(status=504, headers={"Cache-Control": "no-store"})
    except httpx.HTTPError:
        response = HttpResponse(status=502, headers={"Cache-Control": "no-store"})

    logger.info(
        "map_tile cache=%s status=%d bytes=%d duration_ms=%.1f",
        outcome,
        response.status_code,
        size,
        (monotonic() - started) * 1000,
    )
    return response
