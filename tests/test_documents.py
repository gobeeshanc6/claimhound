from datetime import date

import pytest

from claimhound.context.documents import clause_exists, documents, read_section, search


def test_documents_carry_their_governance_metadata():
    wording = documents()["policy_wording"]
    assert wording.owner == "Legal & Compliance"
    assert wording.last_reviewed == date(2026, 9, 15)
    assert documents()["claims_handbook"].owner == "Claims Operations"


def test_wording_is_split_into_numbered_sections():
    section = read_section("policy_wording", "6.1")
    assert section.title == "Pre-existing conditions"
    assert "2.4" in section.text


def test_unknown_section_raises():
    with pytest.raises(KeyError):
        read_section("policy_wording", "99.9")


def test_search_finds_the_relevant_clause_first():
    assert search("cruciate ligament waiting period")[0].section == "5.3"
    assert search("prescription diet food")[0].section == "6.5"


def test_search_ignores_empty_queries():
    assert search("the and of") == []


def test_clause_exists_checks_the_wording():
    assert clause_exists("4.2")
    assert not clause_exists("4.9")
