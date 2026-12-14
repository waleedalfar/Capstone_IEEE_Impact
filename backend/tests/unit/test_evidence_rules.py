"""D-56 rules that need no database: when evidence can be replaced, link checks, and withdrawn evidence's pending points."""
import pytest

from app import policies
from app.modules.growth import drafts, scoring
from app.policies import loader


@pytest.mark.parametrize("status,until_validated,needs_work_only", [
    ("scoring", False, False), ("ai_scored", True, False), ("awaiting_review", True, False),
    ("needs_work", True, True), ("ai_error", True, False), ("validated", False, False), ("withdrawn", False, False),
])
def test_replace_rule(status, until_validated, needs_work_only):
    assert policies.resubmit_rule().can_replace(status) is until_validated
    with loader.override(RESUBMIT_UNTIL="needs_work"):
        assert policies.resubmit_rule().can_replace(status) is needs_work_only


def test_links_are_checked_and_deduped():
    assert drafts.clean_links([" https://a.example ", "", "https://a.example", "http://b.example"]) == ["https://a.example", "http://b.example"]
    with pytest.raises(drafts.DraftError):
        drafts.clean_links(["ftp://a.example"])
    with loader.override(EVIDENCE_MAX_LINKS=1), pytest.raises(drafts.DraftError):
        drafts.clean_links(["https://a.example", "https://b.example"])


def test_withdrawn_evidence_has_no_pending_points():
    ledger = [{"kind": "provisional", "points": 12, "skill_id": "cad", "evidence_id": "e1"},
              {"kind": "provisional", "points": 8, "skill_id": "cad", "evidence_id": "e2"}]
    evs = [{"id": "e1", "skill_id": "cad", "activity_type": "create", "difficulty": "moderate", "status": "withdrawn"},
           {"id": "e2", "skill_id": "cad", "activity_type": "create", "difficulty": "moderate", "status": "awaiting_review"}]
    inp = scoring.GrowthInputs(user_id="u", career=None, freeform_skills=["CAD"], ledger=ledger, evidence=evs,
                               senior_by_evidence={}, endorsed_skills=set(), unlocked={}, opportunities=[])
    body = scoring.compute(inp, policies.scoring_rules(), provisional_counts=False, verified_requires="admin_endorsement",
                           unlock_match=policies.unlock_match())
    assert body["totals"]["pending"] == 8 and body["skills"][0]["pendingPoints"] == 8
