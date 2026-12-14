import pytest
from rest_framework.test import APIClient

from audit.models import AuditEvent


@pytest.mark.django_db
def test_ai_brain_bilingual_intent_routing_zero_ballot_logging_and_screen_policy():
    client = APIClient()

    health = client.get("/api/v1/ai/health/")
    assert health.status_code == 200
    assert health.json()["ballot_transcript_logging"] is False
    assert health.json()["fast_path_enabled"] is True

    audit_before = AuditEvent.objects.count()

    # Urdu numbered candidate choice on NA_BALLOT
    ur_pick = client.post(
        "/api/v1/ai/interpret/",
        {"utterance": "آپشن دو", "screen": "NA_BALLOT", "language": "ur", "option_count": 4},
        format="json",
    )
    assert ur_pick.status_code == 200
    assert ur_pick.json()["action"] == "SELECT_OPTION"
    assert ur_pick.json()["payload"]["option_number"] == 2

    # English CNIC extraction on PRE_VOTING_LOGIN
    cnic_cmd = client.post(
        "/api/v1/ai/interpret/",
        {"utterance": "35202-1111111-1", "screen": "PRE_VOTING_LOGIN", "language": "en"},
        format="json",
    )
    assert cnic_cmd.status_code == 200
    assert cnic_cmd.json()["action"] == "ENTER_CNIC"
    assert cnic_cmd.json()["payload"]["cnic"] == "3520211111111"

    # SELECT_OPTION strictly disallowed on PRE_VOTING_LOGIN -> safe CLARIFY fallback
    blocked_action = client.post(
        "/api/v1/ai/interpret/",
        {"utterance": "two", "screen": "PRE_VOTING_LOGIN", "language": "en"},
        format="json",
    )
    assert blocked_action.status_code == 200
    assert blocked_action.json()["action"] == "CLARIFY"

    # Wake-word triggers OPEN_CHATBOT
    wake = client.post(
        "/api/v1/ai/interpret/",
        {"utterance": "مدد", "screen": "NA_BALLOT", "language": "ur"},
        format="json",
    )
    assert wake.status_code == 200
    assert wake.json()["action"] == "OPEN_CHATBOT"

    # Strict ADR-012 / ADR-021 invariant: ZERO audit/DB rows created during ballot voice turns!
    assert AuditEvent.objects.count() == audit_before


@pytest.mark.django_db
def test_scoped_chatbot_grounds_answers_and_refuses_partisan_questions():
    client = APIClient()

    # Partisan refusal in English
    en_partisan = client.post(
        "/api/v1/ai/assistant/",
        {"question": "Who should I vote for in NA-128?", "language": "en"},
        format="json",
    )
    assert en_partisan.status_code == 200
    assert en_partisan.json()["refused_partisan"] is True
    assert en_partisan.json()["topic_id"] == "partisan_refusal"

    # Partisan refusal in Urdu
    ur_partisan = client.post(
        "/api/v1/ai/assistant/",
        {"question": "مجھے کس کو ووٹ دینا چاہیے؟", "language": "ur"},
        format="json",
    )
    assert ur_partisan.status_code == 200
    assert ur_partisan.json()["refused_partisan"] is True

    # Grounded privacy explanation in Urdu
    privacy_q = client.post(
        "/api/v1/ai/assistant/",
        {"question": "کیا میرا ووٹ خفیہ رہے گا؟", "language": "ur"},
        format="json",
    )
    assert privacy_q.status_code == 200
    assert privacy_q.json()["refused_partisan"] is False
    assert privacy_q.json()["topic_id"] == "privacy_anonymity"
    assert "خفیہ" in privacy_q.json()["reply"]

    # Screen-aware guidance on NA_BALLOT
    screen_q = client.post(
        "/api/v1/ai/assistant/",
        {"question": "What should I do next?", "language": "en", "screen": "NA_BALLOT"},
        format="json",
    )
    assert screen_q.status_code == 200
    assert screen_q.json()["topic_id"] == "screen_guidance_na_ballot"
    assert "National Assembly" in screen_q.json()["reply"]

    # Roman Urdu conversational question + greeting
    greeting = client.post(
        "/api/v1/ai/assistant/",
        {"question": "Assalam o alaikum", "language": "ur", "screen": "PRE_VOTING_LOGIN"},
        format="json",
    )
    assert greeting.status_code == 200
    assert greeting.json()["topic_id"] == "greeting"

    roman_ur = client.post(
        "/api/v1/ai/assistant/",
        {"question": "Kya main apna choice badal sakta hoon?", "language": "en", "screen": "FINAL_REVIEW"},
        format="json",
    )
    assert roman_ur.status_code == 200
    assert roman_ur.json()["topic_id"] == "draft_confirm_change"
