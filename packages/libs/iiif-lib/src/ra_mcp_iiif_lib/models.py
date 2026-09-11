"""Data models for IIIF collections and manifests."""

from enum import StrEnum

from pydantic import BaseModel


class IIIFManifest(BaseModel):
    """IIIF manifest reference."""

    id: str
    label: str | None = None


class IIIFCollection(BaseModel):
    """IIIF collection information."""

    id: str
    label: str | None = None
    manifests: list[IIIFManifest] = []


class IIIFCanvas(BaseModel):
    """A single canvas (page) from a IIIF manifest."""

    id: str
    label: str | None = None
    image_url: str = ""
    alto_url: str = ""


class IIIFManifestDetail(BaseModel):
    """Parsed IIIF manifest with canvas/image details."""

    id: str
    label: str | None = None
    canvases: list[IIIFCanvas] = []


class ManifestAccess(StrEnum):
    """Whether a IIIF resource can be served to an unauthenticated client.

    Riksarkivet serves image material openly only when it is free of personal-data
    and secrecy restrictions, rights-marked with an open licence (PDM/CC-BY/CC0),
    and old enough. A resource failing that test answers 403 ("resursen saknar
    rättighetsmärkning") on both the Presentation and Image APIs, so probing the
    manifest answers the question for every page of the volume at once.
    """

    OK = "ok"
    RESTRICTED = "restricted"
    MISSING = "missing"
    RATE_LIMITED = "rate_limited"
    #: The probe produced no usable verdict (transport error, or an undocumented
    #: status). Callers must fail open on this — see ``probe_manifest``.
    UNKNOWN = "unknown"
