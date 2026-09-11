"""Data models for OAI-PMH metadata."""

from pydantic import BaseModel


class OAIPMHMetadata(BaseModel):
    """
    Document metadata from OAI-PMH GetRecord response.

    Maps to EAD metadata fields returned by the OAI-PMH API.
    """

    identifier: str  # Record identifier (e.g., "SE/RA/310187/1")
    title: str | None = None  # EAD unittitle
    unitid: str | None = None  # EAD unitid
    repository: str | None = None  # EAD repository name
    nad_link: str | None = None  # Link to bildvisning (dao[@xlink:role="TEXT"])
    datestamp: str | None = None  # Last modified timestamp
    unitdate: str | None = None  # EAD unitdate - date range of the document
    description: str | None = None  # EAD scopecontent - detailed description
    iiif_manifest: str | None = None  # IIIF manifest URL (dao[@xlink:role="MANIFEST"])
    iiif_image: str | None = None  # Direct IIIF image URL (dao[@xlink:role="IMAGE"])

    @property
    def is_openly_licensed(self) -> bool | None:
        """Whether this record's images are served openly via the IIIF APIs.

        Riksarkivet includes the MANIFEST dao only for rights-marked material
        ("Notera att länk till IIIF-manifest finns med endast om bilden har en
        explicit rättighetsmärkning"), so its presence answers the question without
        a network probe. Restricted material keeps its bildvisning link and loses
        the manifest link — which is exactly why a viewer that derives image URLs
        from the bildvisning link alone cannot tell the two apart.

        Returns:
            True when the manifest dao is present, False when the record has a
            viewer link but no manifest, and None when the record carries no
            digital objects at all (not digitised — a different question).
        """
        if self.iiif_manifest:
            return True
        if self.nad_link:
            return False
        return None
