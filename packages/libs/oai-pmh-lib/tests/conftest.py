"""Shared fixtures for oai-pmh package tests."""

from pathlib import Path

import pytest


FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture()
def oai_pmh_xml() -> bytes:
    """OAI-PMH GetRecord response with EAD metadata."""
    return (FIXTURES / "oai_pmh_response.xml").read_bytes()


@pytest.fixture()
def oai_pmh_xml_restricted() -> bytes:
    """OAI-PMH GetRecord response for material that is not rights-marked.

    Riksarkivet emits the MANIFEST and IMAGE daos only for material with an explicit
    open licence; the bildvisning (TEXT) dao survives. Modelled on the live record for
    SE/SPF/1/ES/2/F 1 HA/233 (1998).
    """
    return (FIXTURES / "oai_pmh_response_restricted.xml").read_bytes()
