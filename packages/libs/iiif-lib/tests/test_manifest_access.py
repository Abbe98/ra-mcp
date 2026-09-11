"""Tests for manifest access probing (probe_manifest, fetch_manifest_with_access).

Riksarkivet serves image material openly only when it is rights-marked with an open
licence; a resource that is not answers 403 on the Presentation API. Because rights
marking applies to the whole resource, probing the manifest answers for every page
of the volume at once — which is what these tests pin down.
"""

import httpx
import pytest
import respx

from ra_mcp_common.http_client import HTTPClient
from ra_mcp_iiif_lib import IIIFClient, ManifestAccess
from ra_mcp_iiif_lib.client import _probe_cache


MANIFEST_ID = "R0001203"
MANIFEST_URL = "https://lbiiif.riksarkivet.se/arkis!R0001203/manifest"


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    _probe_cache.clear()
    yield
    _probe_cache.clear()


@pytest.fixture
async def client():
    http = HTTPClient()
    yield IIIFClient(http_client=http)
    await http.aclose()


# ---------------------------------------------------------------------------
# probe_manifest
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,expected",
    [
        pytest.param(200, ManifestAccess.OK, id="open"),
        pytest.param(403, ManifestAccess.RESTRICTED, id="no-rights-marking"),
        pytest.param(404, ManifestAccess.MISSING, id="missing"),
        pytest.param(429, ManifestAccess.RATE_LIMITED, id="rate-limited"),
        pytest.param(500, ManifestAccess.UNKNOWN, id="server-error"),
        # 503 appears nowhere in Riksarkivet's documented status table, so it must not
        # be read as a rights denial — failing open is the safe reading.
        pytest.param(503, ManifestAccess.UNKNOWN, id="undocumented-503"),
    ],
)
@respx.mock
async def test_probe_manifest_maps_status_to_verdict(respx_mock, client, status, expected):
    respx_mock.head(MANIFEST_URL).mock(return_value=httpx.Response(status))

    assert await client.probe_manifest(MANIFEST_ID) is expected


@respx.mock
async def test_probe_manifest_unknown_on_transport_error(respx_mock, client):
    respx_mock.head(MANIFEST_URL).mock(side_effect=httpx.ConnectError("refused"))

    assert await client.probe_manifest(MANIFEST_ID) is ManifestAccess.UNKNOWN


@respx.mock
async def test_probe_manifest_caches_verdict(respx_mock, client):
    route = respx_mock.head(MANIFEST_URL).mock(return_value=httpx.Response(403))

    assert await client.probe_manifest(MANIFEST_ID) is ManifestAccess.RESTRICTED
    assert await client.probe_manifest(MANIFEST_ID) is ManifestAccess.RESTRICTED

    assert route.call_count == 1


@respx.mock
async def test_probe_manifest_does_not_cache_unknown(respx_mock, client):
    """An inconclusive probe is usually transient — caching it would strand a volume."""
    route = respx_mock.head(MANIFEST_URL).mock(return_value=httpx.Response(503))

    await client.probe_manifest(MANIFEST_ID)
    await client.probe_manifest(MANIFEST_ID)

    assert route.call_count == 2


@respx.mock
async def test_probe_manifest_accepts_arkis_prefix(respx_mock, client):
    route = respx_mock.head(MANIFEST_URL).mock(return_value=httpx.Response(200))

    assert await client.probe_manifest("arkis!R0001203") is ManifestAccess.OK
    assert route.call_count == 1


# ---------------------------------------------------------------------------
# fetch_manifest_with_access
# ---------------------------------------------------------------------------


@respx.mock
async def test_fetch_manifest_with_access_reports_restricted(respx_mock, client):
    """A 403 must read as "restricted", not as "no pages found"."""
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(403))

    manifest, access = await client.fetch_manifest_with_access(MANIFEST_URL)

    assert manifest is None
    assert access is ManifestAccess.RESTRICTED


@respx.mock
async def test_fetch_manifest_with_access_reports_missing(respx_mock, client):
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(404))

    manifest, access = await client.fetch_manifest_with_access(MANIFEST_URL)

    assert manifest is None
    assert access is ManifestAccess.MISSING


@respx.mock
async def test_fetch_manifest_with_access_ok(respx_mock, client):
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json={"id": MANIFEST_URL, "label": {"sv": ["Protokoll"]}, "items": []}))

    manifest, access = await client.fetch_manifest_with_access(MANIFEST_URL)

    assert access is ManifestAccess.OK
    assert manifest is not None
    assert manifest.label == "Protokoll"


@respx.mock
async def test_fetch_manifest_with_access_unknown_on_network_error(respx_mock, client):
    respx_mock.get(MANIFEST_URL).mock(side_effect=httpx.ConnectError("refused"))

    manifest, access = await client.fetch_manifest_with_access(MANIFEST_URL)

    assert manifest is None
    assert access is ManifestAccess.UNKNOWN
