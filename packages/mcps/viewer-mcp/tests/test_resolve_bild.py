"""Tests for bild_id resolution (bild_resolve_document and _parse_bild_id)."""

import httpx
import pytest
import respx

from ra_mcp_common.http_client import HTTPClient
from ra_mcp_iiif_lib import ManifestAccess
from ra_mcp_iiif_lib.client import _probe_cache
from ra_mcp_viewer_mcp.resolve import _parse_bild_id, bild_resolve_document


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    """Verdicts are cached per manifest id across the process — isolate each test."""
    _probe_cache.clear()
    yield
    _probe_cache.clear()


@pytest.fixture
async def open_material(respx_mock):
    """Mock every manifest probe as openly licensed, and hand back a client to inject."""
    respx_mock.head(url__regex=r"https://lbiiif\.riksarkivet\.se/.*").mock(return_value=httpx.Response(200))
    client = HTTPClient()
    yield client
    await client.aclose()


# ---------------------------------------------------------------------------
# _parse_bild_id
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bild_id,expected",
    [
        pytest.param("C0056829_00001", ("C0056829", "00001"), id="standard"),
        pytest.param("H0000459_00005", ("H0000459", "00005"), id="h-prefix"),
        pytest.param("A0012345_00100", ("A0012345", "00100"), id="a-prefix"),
        pytest.param("R0001203_00010", ("R0001203", "00010"), id="r-prefix"),
    ],
)
def test_parse_bild_id(bild_id: str, expected: tuple[str, str]):
    assert _parse_bild_id(bild_id) == expected


@pytest.mark.parametrize(
    "bad_id",
    [
        pytest.param("", id="empty"),
        pytest.param("C0056829", id="no-underscore"),
        pytest.param("_00001", id="leading-underscore-only"),
    ],
)
def test_parse_bild_id_invalid(bad_id: str):
    with pytest.raises(ValueError, match="Invalid bild_id format"):
        _parse_bild_id(bad_id)


# ---------------------------------------------------------------------------
# bild_resolve_document
# ---------------------------------------------------------------------------


@respx.mock(assert_all_called=False)
async def test_resolve_single_bild_id(open_material):
    result = await bild_resolve_document(["C0056829_00001"], http_client=open_material)

    assert len(result.image_urls) == 1
    assert "C0056829_00001" in result.image_urls[0]
    assert result.image_urls[0].startswith("https://lbiiif.riksarkivet.se/")

    assert len(result.text_layer_urls) == 1
    assert "C0056829_00001.xml" in result.text_layer_urls[0]

    assert len(result.bildvisning_urls) == 1
    assert "C0056829_00001" in result.bildvisning_urls[0]

    assert result.page_numbers == [1]
    assert "C0056829_00001" in result.document_info


@respx.mock(assert_all_called=False)
async def test_resolve_multiple_bild_ids(open_material):
    ids = ["C0056829_00001", "C0056829_00002", "C0056829_00003"]
    result = await bild_resolve_document(ids, http_client=open_material)

    assert len(result.image_urls) == 3
    assert len(result.text_layer_urls) == 3
    assert len(result.bildvisning_urls) == 3
    assert result.page_numbers == [1, 2, 3]


@respx.mock(assert_all_called=False)
async def test_resolve_with_highlight(open_material):
    result = await bild_resolve_document(["C0056829_00001"], highlight_term="Anna", http_client=open_material)

    assert "Anna" in result.bildvisning_urls[0]


@respx.mock(assert_all_called=False)
async def test_resolve_strips_whitespace(open_material):
    result = await bild_resolve_document(["  C0056829_00001  "], http_client=open_material)

    assert len(result.image_urls) == 1
    assert "C0056829_00001" in result.image_urls[0]


async def test_resolve_empty_list_raises():
    with pytest.raises(ValueError, match="must not be empty"):
        await bild_resolve_document([])


async def test_resolve_invalid_id_raises():
    with pytest.raises(ValueError, match="Invalid bild_id format"):
        await bild_resolve_document(["bad-id"])


@respx.mock(assert_all_called=False)
async def test_resolve_url_structure(open_material):
    """Verify the generated URLs follow Riksarkivet's conventions."""
    result = await bild_resolve_document(["C0056829_00001"], http_client=open_material)

    # IIIF: https://lbiiif.riksarkivet.se/arkis!{manifest}_{page}/full/max/0/default.jpg
    assert result.image_urls[0] == "https://lbiiif.riksarkivet.se/arkis!C0056829_00001/full/max/0/default.jpg"

    # ALTO: https://sok.riksarkivet.se/dokument/alto/{first4}/{manifest}/{manifest}_{page}.xml
    assert result.text_layer_urls[0] == "https://sok.riksarkivet.se/dokument/alto/C005/C0056829/C0056829_00001.xml"

    # Bildvisning: https://sok.riksarkivet.se/bildvisning/{manifest}_{page}
    assert result.bildvisning_urls[0] == "https://sok.riksarkivet.se/bildvisning/C0056829_00001"


@respx.mock(assert_all_called=False)
async def test_resolve_compound_manifest_id(open_material):
    """bild_id with a longer manifest portion (e.g. H0000459_00005)."""
    result = await bild_resolve_document(["H0000459_00005"], http_client=open_material)

    assert "H0000459_00005" in result.image_urls[0]
    assert result.page_numbers == [5]


# ---------------------------------------------------------------------------
# Access verdicts
# ---------------------------------------------------------------------------


@respx.mock(assert_all_called=False)
async def test_resolve_probes_manifest_once_per_volume(respx_mock):
    """Rights marking covers a volume, so N pages of one volume cost one probe."""
    route = respx_mock.head(url__regex=r"https://lbiiif\.riksarkivet\.se/.*").mock(return_value=httpx.Response(200))

    http = HTTPClient()
    try:
        result = await bild_resolve_document(
            ["C0056829_00001", "C0056829_00002", "C0056829_00003"],
            http_client=http,
        )
    finally:
        await http.aclose()

    assert route.call_count == 1
    assert result.access is ManifestAccess.OK


@respx.mock(assert_all_called=False)
async def test_resolve_marks_restricted_on_403(respx_mock):
    respx_mock.head(url__regex=r"https://lbiiif\.riksarkivet\.se/.*").mock(return_value=httpx.Response(403))

    http = HTTPClient()
    try:
        result = await bild_resolve_document(["C0056829_00001"], http_client=http)
    finally:
        await http.aclose()

    assert result.access is ManifestAccess.RESTRICTED
    # The fallback is the bildvisning page — the thing the user can actually open.
    assert result.fallback_url == "https://sok.riksarkivet.se/bildvisning/C0056829_00001"


@respx.mock(assert_all_called=False)
async def test_resolve_fails_open_on_unclassifiable_status(respx_mock):
    """503 is not a documented Riksarkivet status — don't infer a denial from it."""
    respx_mock.head(url__regex=r"https://lbiiif\.riksarkivet\.se/.*").mock(return_value=httpx.Response(503))

    http = HTTPClient()
    try:
        result = await bild_resolve_document(["C0056829_00001"], http_client=http)
    finally:
        await http.aclose()

    assert result.access is ManifestAccess.UNKNOWN


@respx.mock(assert_all_called=False)
async def test_resolve_mixed_volumes_opens_viewer(respx_mock):
    """One restricted volume among several must not close the door on the rest."""
    respx_mock.head(url__regex=r".*arkis!C0056829/manifest").mock(return_value=httpx.Response(403))
    respx_mock.head(url__regex=r".*arkis!R0001203/manifest").mock(return_value=httpx.Response(200))

    http = HTTPClient()
    try:
        result = await bild_resolve_document(["C0056829_00001", "R0001203_00010"], http_client=http)
    finally:
        await http.aclose()

    assert result.access is ManifestAccess.OK
