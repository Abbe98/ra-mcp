"""
IIIF client for Riksarkivet.
"""

import logging
import time
from collections import OrderedDict

import httpx

from ra_mcp_common.http_client import HTTPClient
from ra_mcp_common.telemetry import get_meter, get_tracer
from ra_mcp_iiif_lib.config import COLLECTION_API_BASE_URL, IIIF_MANIFEST_API_BASE_URL
from ra_mcp_iiif_lib.models import IIIFCanvas, IIIFCollection, IIIFManifest, IIIFManifestDetail, ManifestAccess


logger = logging.getLogger("ra_mcp.iiif_client")

_tracer = get_tracer("ra_mcp.iiif_client")
_meter = get_meter("ra_mcp.iiif_client")
_probe_counter = _meter.create_counter("ra_mcp.iiif.manifest_probes", unit="{probe}", description="IIIF manifest access probes by verdict")

#: Maps a manifest response status to an access verdict. Anything absent from this
#: table (including 503, which Riksarkivet does not document) falls through to
#: UNKNOWN so the caller fails open rather than hiding material it cannot classify.
_STATUS_VERDICTS = {
    200: ManifestAccess.OK,
    403: ManifestAccess.RESTRICTED,
    404: ManifestAccess.MISSING,
    429: ManifestAccess.RATE_LIMITED,
}


class _TTLCache:
    """Tiny TTL + LRU cache for manifest access verdicts.

    Rights marking changes on archival timescales, so a short in-process TTL is
    plenty; the point is to collapse the per-page and per-thumbnail probes of a
    single viewing session into one request.
    """

    def __init__(self, max_entries: int = 256, ttl: float = 900.0):
        self._max_entries = max_entries
        self._ttl = ttl
        self._entries: OrderedDict[str, tuple[ManifestAccess, float]] = OrderedDict()

    def get(self, key: str) -> ManifestAccess | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if time.monotonic() >= expires_at:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    def put(self, key: str, value: ManifestAccess) -> None:
        self._entries[key] = (value, time.monotonic() + self._ttl)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()


_probe_cache = _TTLCache()


class IIIFClient:
    """Client for IIIF collections and manifests."""

    def __init__(self, http_client: HTTPClient):
        self.http_client = http_client

    async def get_collection(self, pid: str, timeout: int = 30) -> IIIFCollection | None:
        """Get IIIF collection with typed model.

        Args:
            pid: Persistent identifier for the collection.
            timeout: Request timeout in seconds.

        Returns:
            Parsed collection with manifests, or None on fetch failure.
        """
        with _tracer.start_as_current_span("IIIFClient.get_collection", attributes={"iiif.pid": pid}) as span:
            url = f"{COLLECTION_API_BASE_URL}/{pid}"
            data, _ = await self._fetch_json(url, timeout)
            if not data:
                span.set_attribute("iiif.result", "not_found")
                return None

            manifests = self._parse_manifests(data.get("items", []))
            span.set_attribute("iiif.manifests_found", len(manifests))

            return IIIFCollection(
                id=data.get("id", pid),
                label=self._extract_iiif_label(data.get("label")),
                manifests=manifests,
            )

    def _parse_manifests(self, items: list[dict]) -> list[IIIFManifest]:
        """Parse Manifest items from a IIIF collection items list."""
        manifests: list[IIIFManifest] = []
        for item in items:
            if item.get("type") != "Manifest":
                continue
            url = item.get("id", "")
            manifests.append(
                IIIFManifest(
                    id=self._extract_manifest_identifier(url) or url,
                    label=self._extract_iiif_label(item.get("label")),
                )
            )
        return manifests

    async def fetch_manifest(self, manifest_url: str, timeout: int = 30) -> IIIFManifestDetail | None:
        """Fetch and parse a IIIF manifest, extracting canvas image URLs.

        Args:
            manifest_url: Full URL to the IIIF manifest JSON.
            timeout: Request timeout in seconds.

        Returns:
            Parsed manifest with canvases, or None on fetch failure.
        """
        manifest, _ = await self.fetch_manifest_with_access(manifest_url, timeout)
        return manifest

    async def fetch_manifest_with_access(self, manifest_url: str, timeout: int = 30) -> tuple[IIIFManifestDetail | None, ManifestAccess]:
        """Fetch a manifest and report why it failed when it did.

        Same work as :meth:`fetch_manifest` — no extra request — but the response
        status is mapped to a :class:`ManifestAccess` verdict so a caller can say
        "this material is not openly licensed" instead of "no pages found".

        Returns:
            ``(manifest, access)``. The manifest is None unless access is OK.
        """
        with _tracer.start_as_current_span("IIIFClient.fetch_manifest", attributes={"iiif.manifest_url": manifest_url}) as span:
            data, status = await self._fetch_json(manifest_url, timeout)
            if not data:
                access = _STATUS_VERDICTS.get(status or -1, ManifestAccess.UNKNOWN)
                span.set_attribute("iiif.result", "not_found")
                span.set_attribute("iiif.access", access.value)
                _probe_counter.add(1, {"iiif.access": access.value, "iiif.probe": "fetch"})
                return None, access

            canvases = self._parse_canvases(data.get("items", []))
            span.set_attribute("iiif.canvases_found", len(canvases))
            span.set_attribute("iiif.access", ManifestAccess.OK.value)
            _probe_counter.add(1, {"iiif.access": ManifestAccess.OK.value, "iiif.probe": "fetch"})

            return (
                IIIFManifestDetail(
                    id=data.get("id", manifest_url),
                    label=self._extract_iiif_label(data.get("label")),
                    canvases=canvases,
                ),
                ManifestAccess.OK,
            )

    @staticmethod
    def manifest_url(manifest_id: str) -> str:
        """Build the manifest URL for a manifest identifier (``arkis!`` prefix optional)."""
        return f"{IIIF_MANIFEST_API_BASE_URL}{manifest_id.removeprefix('arkis!')}/manifest"

    async def probe_manifest(self, manifest_id: str, timeout: float = 5.0) -> ManifestAccess:
        """Check whether a volume's images can be served to an unauthenticated client.

        Rights marking is a property of the resource, not of an individual scan, so one
        HEAD against the manifest answers for every page of the volume. Results are
        cached per manifest id, so a document is probed once no matter how many pages,
        thumbnails or repeat views follow.

        A verdict of UNKNOWN means the probe failed to classify, not that access was
        denied — callers must fail open on it. Two reasons that matters here: 503 is not
        in Riksarkivet's documented status table at all, and material under the age
        cutoff is viewable to a *logged-in* browser while this server-side probe carries
        no session cookie and would see a denial.
        """
        cached = _probe_cache.get(manifest_id)
        if cached is not None:
            return cached

        url = self.manifest_url(manifest_id)
        with _tracer.start_as_current_span("IIIFClient.probe_manifest", attributes={"iiif.manifest_id": manifest_id}) as span:
            status = await self.http_client.head(url, timeout=timeout)
            access = _STATUS_VERDICTS.get(status if status is not None else -1, ManifestAccess.UNKNOWN)
            span.set_attribute("iiif.access", access.value)
            if status is not None:
                span.set_attribute("http.response.status_code", status)
            _probe_counter.add(1, {"iiif.access": access.value, "iiif.probe": "head"})

        # Don't cache an inconclusive verdict: it is usually a timeout or a transient
        # fault, and caching it would keep a whole volume mis-classified for the TTL.
        if access is not ManifestAccess.UNKNOWN:
            _probe_cache.put(manifest_id, access)
        return access

    def _parse_canvases(self, items: list[dict]) -> list[IIIFCanvas]:
        """Parse Canvas items from a IIIF manifest items list."""
        canvases: list[IIIFCanvas] = []
        for item in items:
            if item.get("type") != "Canvas":
                continue
            canvases.append(
                IIIFCanvas(
                    id=item.get("id", ""),
                    label=self._extract_iiif_label(item.get("label")),
                    image_url=self._extract_painting_image(item),
                    alto_url=self._extract_alto_url(item),
                )
            )
        return canvases

    @staticmethod
    def _extract_alto_url(canvas: dict) -> str:
        """Extract ALTO XML URL from a Canvas's seeAlso references.

        Checks type, format, and profile fields — different providers use
        different conventions (Riksarkivet: type="ALTO", Wellcome: profile contains "alto").
        """
        for ref in canvas.get("seeAlso", []):
            searchable = f"{ref.get('type', '')} {ref.get('format', '')} {ref.get('profile', '')}".lower()
            if "alto" in searchable:
                return ref.get("id", "")
        return ""

    def _extract_painting_image(self, canvas: dict) -> str:
        """Extract image URL from a Canvas's painting annotation."""
        for annotation_page in canvas.get("items", []):
            for annotation in annotation_page.get("items", []):
                if annotation.get("motivation") == "painting":
                    body = annotation.get("body", {})
                    return body.get("id", "")
        return ""

    def _extract_manifest_identifier(self, manifest_url: str) -> str:
        """Extract manifest identifier from URL.

        For ``https://…/arkis!R0001203/manifest`` returns ``arkis!R0001203``.
        For ``https://…/arkis/R0001203`` returns ``R0001203``.
        """
        if not manifest_url:
            return ""

        segments = manifest_url.rstrip("/").split("/")
        if "/manifest" in manifest_url and len(segments) >= 2:
            return segments[-2]
        return segments[-1] if segments else ""

    # -- IIIF label helpers --

    def _extract_iiif_label(self, label: str | dict | list | None, default: str = "Unknown") -> str:
        """Extract a display string from a IIIF label (language map, string, or None)."""
        if not label:
            return default
        if isinstance(label, str):
            return label
        if isinstance(label, dict):
            return self._label_from_language_map(label) or default
        return default

    def _label_from_language_map(self, language_map: dict) -> str | None:
        """Pick the best label from a IIIF language map (sv > en > none > first)."""
        for key in ("sv", "en", "none"):
            if key in language_map:
                return self._first_str(language_map[key])
        first_key = next(iter(language_map), None)
        if first_key is not None:
            return self._first_str(language_map[first_key])
        return None

    @staticmethod
    def _first_str(value: str | list) -> str:
        """Return the first string from a value that is either a string or a list."""
        if isinstance(value, list) and value:
            return str(value[0])
        return str(value)

    # -- HTTP --

    async def _fetch_json(self, url: str, timeout: int) -> tuple[dict | None, int | None]:
        """Fetch JSON from a URL, returning ``(data, status)``.

        The status is kept so callers can tell a rights denial (403) apart from an
        empty or missing resource — collapsing every failure into None made
        "restricted" indistinguishable from "no pages found".
        """
        try:
            return await self.http_client.get_json(url, timeout=timeout), 200
        except httpx.HTTPStatusError as e:
            logger.warning("Failed to fetch IIIF resource from %s: HTTP %d", url, e.response.status_code)
            return None, e.response.status_code
        except Exception as e:
            logger.warning("Failed to fetch IIIF resource from %s: %s", url, e)
            return None, None
