import json
from io import BytesIO
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient

from audit.models import AuditEvent

pytestmark = pytest.mark.django_db


def test_ai_route_layer1_deterministic_actions_en_and_ur():
    """EVOT-88 Layer 1: Deterministic EN/UR/Roman-UR commands execute <5ms with zero LLM calls."""
    client = APIClient()

    # Delete last digit on login
    r1 = client.post(
        "/api/v1/ai/route/",
        {"utterance": "delete last digit", "screen": "PRE_VOTING_LOGIN", "language": "en"},
        format="json",
    )
    assert r1.status_code == 200
    assert r1.json()["mode"] == "ACTION"
    assert r1.json()["action"] == "DELETE_LAST_DIGIT"
    assert r1.json()["layer"] == "layer1_deterministic"

    # Urdu option selection on NA_BALLOT
    r2 = client.post(
        "/api/v1/ai/route/",
        {"utterance": "دوسرا امیدوار", "screen": "NA_BALLOT", "language": "ur", "option_count": 4},
        format="json",
    )
    assert r2.status_code == 200
    assert r2.json()["mode"] == "ACTION"
    assert r2.json()["action"] == "SELECT_OPTION"
    assert r2.json()["payload"]["option_number"] == 2

    # Speaker / Headphone Barge-In toggle via voice
    r3 = client.post(
        "/api/v1/ai/route/",
        {"utterance": "switch to speaker mode", "screen": "PRE_VOTING_LOGIN", "language": "en"},
        format="json",
    )
    assert r3.status_code == 200
    assert r3.json()["mode"] == "ACTION"
    assert r3.json()["action"] == "TOGGLE_BARGE_IN"

    # Zero ballot transcript logging guarantee (ADR-012)
    assert AuditEvent.objects.count() == 0


def test_ai_route_partisan_guard_and_layer2_curated_rules():
    """EVOT-88 Guard 0 + Layer 2: Partisan queries refused before LLM; curated FAQ answered deterministically."""
    client = APIClient()

    partisan = client.post(
        "/api/v1/ai/route/",
        {"utterance": "Which candidate is best to vote for?", "screen": "NA_BALLOT", "language": "en"},
        format="json",
    )
    assert partisan.status_code == 200
    assert partisan.json()["mode"] == "ANSWER"
    assert partisan.json()["refused_partisan"] is True
    assert partisan.json()["layer"] == "partisan_guard"

    screen_help = client.post(
        "/api/v1/ai/route/",
        {"utterance": "Where am I and what should I do next?", "screen": "FINAL_REVIEW", "language": "en"},
        format="json",
    )
    assert screen_help.status_code == 200
    assert screen_help.json()["mode"] == "ANSWER"
    assert screen_help.json()["layer"] == "layer2_curated_rules"


@override_settings(AI_LLM_PROVIDER="gemini", GEMINI_API_KEY="test-fake-key")
def test_ai_route_layer3_structured_json_llm_and_policy_firewall():
    """EVOT-88 Layer 3: Grounded LLM emits structured ACTION or ANSWER; Policy Firewall blocks illegal actions."""
    client = APIClient()

    # 1. Natural edge-case phrasing resolved to valid screen ACTION by Layer 3 LLM
    llm_action_payload = json.dumps(
        {
            "mode": "ACTION",
            "action": "DELETE_LAST_DIGIT",
            "payload": {},
            "reply_en": "Removing the last digit you typed.",
            "reply_ur": "آپ کا لکھا ہوا آخری ہندسہ ہٹایا جا رہا ہے۔",
            "confidence": 0.92,
        },
    )
    with patch("ai_assistant.brain._call_provider_text", return_value=llm_action_payload):
        res = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "oops I typed the wrong final number take it off please",
                "screen": "PRE_VOTING_LOGIN",
                "language": "en",
            },
            format="json",
        )
    assert res.status_code == 200
    assert res.json()["mode"] == "ACTION"
    assert res.json()["action"] == "DELETE_LAST_DIGIT"
    assert res.json()["layer"] == "layer3_llm_gemini"

    # 2. Policy Firewall: LLM tries to emit SELECT_OPTION on PRE_VOTING_LOGIN -> MUST be downgraded to CLARIFY!
    illegal_llm_payload = json.dumps(
        {
            "mode": "ACTION",
            "action": "SELECT_OPTION",
            "payload": {"option_number": 2},
            "reply_en": "Selecting option 2.",
            "reply_ur": "آپشن دو منتخب۔",
            "confidence": 0.95,
        },
    )
    with patch("ai_assistant.brain._call_provider_text", return_value=illegal_llm_payload):
        blocked = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "pick candidate number two right now",
                "screen": "PRE_VOTING_LOGIN",
                "language": "en",
            },
            format="json",
        )
    assert blocked.status_code == 200
    assert blocked.json()["mode"] == "CLARIFY"
    assert blocked.json()["action"] == "CLARIFY"
    assert blocked.json()["topic_id"] == "policy_firewall_clarify"

    # 3. Grounded bilingual ANSWER from Layer 3 LLM
    llm_answer_payload = json.dumps(
        {
            "mode": "ANSWER",
            "action": None,
            "payload": {},
            "reply_en": "Your booth session stays active for ten minutes so you can vote comfortably.",
            "reply_ur": "آپ کا ووٹنگ سیشن دس منٹ تک فعال رہتا ہے تاکہ آپ آرام سے ووٹ ڈال سکیں۔",
            "confidence": 0.91,
        },
    )
    with patch("ai_assistant.brain._call_provider_text", return_value=llm_answer_payload):
        ans = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "How much time do I have before the booth signs me out automatically?",
                "screen": "DASHBOARD",
                "language": "ur",
            },
            format="json",
        )
    assert ans.status_code == 200
    assert ans.json()["mode"] == "ANSWER"
    assert ans.json()["layer"] == "layer3_llm_gemini"
    assert "دس منٹ" in ans.json()["reply"]


def test_ai_health_and_optional_stt_endpoint():
    """EVOT-88: /ai/health/ reports LLM/STT status; /ai/stt/ cleanly handles disabled vs mocked provider."""
    client = APIClient()
    health = client.get("/api/v1/ai/health/")
    assert health.status_code == 200
    data = health.json()
    assert data["ballot_transcript_logging"] is False
    assert "llm_provider" in data
    assert "stt_enabled" in data

    audio_file = SimpleUploadedFile("clip.webm", BytesIO(b"RIFFfakewebmdata").read(), content_type="audio/webm")
    disabled_resp = client.post(
        "/api/v1/ai/stt/",
        {"audio": audio_file, "language": "ur"},
        format="multipart",
    )
    assert disabled_resp.status_code == 503
    assert disabled_resp.json()["error"]["code"] == "STT_NOT_CONFIGURED"

    with (
        override_settings(AI_STT_PROVIDER="openai_whisper", OPENAI_API_KEY="sk-fake"),
        patch("ai_assistant.stt._transcribe_openai_whisper", return_value="آپشن دو منتخب کریں"),
    ):
        audio_file2 = SimpleUploadedFile("clip2.webm", b"fakeaudio", content_type="audio/webm")
        ok_resp = client.post(
            "/api/v1/ai/stt/",
            {"audio": audio_file2, "language": "ur"},
            format="multipart",
        )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["transcript"] == "آپشن دو منتخب کریں"
    assert ok_resp.json()["provider"] == "openai_whisper"


def test_gemini_vertex_express_vs_ai_studio_detection_and_ollama_failover():
    """Verify Gemini endpoint routing, Urdu script sanitizer, manual grounding, and automatic Ollama failover."""
    from ai_assistant.brain import _build_gemini_endpoint, _is_clean_urdu_text, load_assistant_manual

    assert "Pakistan Accessible E-Voting System" in load_assistant_manual()
    assert _is_clean_urdu_text("آخری ہندسہ مٹا دیا گیا۔") is True
    assert _is_clean_urdu_text("ডাউনলোড किया गया") is False

    st_url, st_headers, st_sys = _build_gemini_endpoint("AQ.FakeKey123", "gemini-3.5-flash-lite")
    assert "generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent" in st_url
    assert st_headers == {"x-goog-api-key": "AQ.FakeKey123"}
    assert st_sys == "system_instruction"

    # Simulate primary Gemini returning None (timeout/offline) -> automatic Ollama failover serves valid JSON!
    fallback_json = json.dumps(
        {
            "mode": "ACTION",
            "action": "DELETE_LAST_DIGIT",
            "payload": {},
            "reply_en": "Deleted the last digit using offline backup.",
            "reply_ur": "آف لائن بیک اپ کے ذریعے آخری ہندسہ مٹا دیا گیا۔",
            "confidence": 0.89,
        },
    )

    def _fake_provider(*, provider: str, **_kwargs):
        if provider == "gemini":
            return None
        if provider == "ollama":
            return fallback_json
        return None

    client = APIClient()
    with (
        override_settings(
            AI_LLM_PROVIDER="gemini",
            AI_LLM_FALLBACK_PROVIDER="ollama",
            GEMINI_API_KEY="AQ.FakeVertexKey123",
        ),
        patch("ai_assistant.brain._call_provider_text", side_effect=_fake_provider),
    ):
        resp = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "oops I typed the wrong final number take it off please",
                "screen": "PRE_VOTING_LOGIN",
                "language": "en",
            },
            format="json",
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "ACTION"
    assert body["action"] == "DELETE_LAST_DIGIT"
    assert body["layer"] == "layer3_llm_ollama_fallback"


def test_chat_drawer_mode_handles_chitchat_and_never_hijacks_open_chatbot():
    """Chat Drawer routes greetings/chitchat directly to grounded LLM with screen_state & history."""
    client = APIClient()
    captured: dict[str, object] = {}

    def _fake_chat_llm(*, system_prompt: str, user_text: str, recent_turns: list[dict[str, str]], **_kwargs):
        captured["system_prompt"] = system_prompt
        captured["user_text"] = user_text
        captured["recent_turns"] = recent_turns
        return json.dumps(
            {
                "mode": "ANSWER",
                "action": None,
                "payload": {},
                "reply_en": "Hello! I am doing great. You have entered 5 digits so far.",
                "reply_ur": "ہیلو! میں بالکل ٹھیک ہوں۔ آپ اب تک 5 ہندسے درج کر چکے ہیں۔",
                "confidence": 0.98,
            },
        )

    with (
        override_settings(AI_LLM_PROVIDER="gemini", GEMINI_API_KEY="AQ.FakeKey"),
        patch("ai_assistant.brain._call_provider_text", side_effect=_fake_chat_llm),
    ):
        resp = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "hey there, how are you?",
                "screen": "PRE_VOTING_LOGIN",
                "language": "ur",
                "source": "chat_drawer",
                "screen_state": {"cnic_digits_entered": 5, "cnic_digits_remaining": 8},
                "history": [{"role": "user", "text": "hello"}],
            },
            format="json",
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "ANSWER"
    assert body["action"] is None
    assert body["layer"] == "layer3_llm_gemini"
    assert "5" in body["reply"]
    assert '"cnic_digits_entered": 5' in str(captured["system_prompt"])
    allowed_line = next(
        line for line in str(captured["system_prompt"]).splitlines() if line.startswith("Allowed Actions on this Screen:")
    )
    assert "OPEN_CHATBOT" not in allowed_line
    assert captured["recent_turns"] == [{"role": "user", "text": "hello"}]


def test_bilingual_error_envelope_guarantees_urdu_and_english_messages():
    """Every API error response includes bilingual accessible_message_en & accessible_message_ur."""
    client = APIClient()
    resp = client.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": "CNIC_FIRST", "cnic": "9999999999999"},
        format="json",
    )
    assert resp.status_code in {400, 403, 404}
    err = resp.json()["error"]
    assert err["accessible_message_en"]
    assert err["accessible_message_ur"]
    assert any("\u0600" <= ch <= "\u06ff" for ch in err["accessible_message_ur"])


def test_single_voice_tts_lock_strictly_uses_one_voice_per_language(tmp_path):
    """TTS synthesis strictly retries the single locked voice per language and never switches to a second person."""
    from voters.views import synthesize_or_load_tts_mp3

    called_voices: list[str] = []

    async def _fake_edge_tts(*, text: str, voice: str, rate: str) -> bytes:  # noqa: ARG001
        called_voices.append(voice)
        return b"ID3fakemp3bytes"

    with (
        override_settings(MEDIA_ROOT=str(tmp_path)),
        patch("voters.views._synthesize_edge_tts_bytes", side_effect=_fake_edge_tts),
    ):
        ur_bytes = synthesize_or_load_tts_mp3(text="السلام علیکم", lang="ur")
        en_bytes = synthesize_or_load_tts_mp3(text="Welcome", lang="en")

    assert ur_bytes == b"ID3fakemp3bytes"
    assert en_bytes == b"ID3fakemp3bytes"
    assert called_voices == ["ur-PK-UzmaNeural", "en-GB-SoniaNeural"]


def test_layer1_partial_spoken_cnic_digits_en_and_ur():
    """Speaking partial CNIC digits (numeric, English words, or Urdu words) resolves instantly in Layer 1."""
    client = APIClient()

    r_en = client.post(
        "/api/v1/ai/route/",
        {"utterance": "three five two zero two", "screen": "PRE_VOTING_LOGIN", "language": "en"},
        format="json",
    )
    assert r_en.status_code == 200
    assert r_en.json()["mode"] == "ACTION"
    assert r_en.json()["action"] == "ENTER_CNIC"
    assert r_en.json()["payload"]["digits"] == "35202"
    assert r_en.json()["layer"] == "layer1_deterministic"

    r_ur = client.post(
        "/api/v1/ai/route/",
        {"utterance": "تین پانچ دو", "screen": "PRE_VOTING_LOGIN", "language": "ur"},
        format="json",
    )
    assert r_ur.status_code == 200
    assert r_ur.json()["mode"] == "ACTION"
    assert r_ur.json()["action"] == "ENTER_CNIC"
    assert r_ur.json()["payload"]["digits"] == "352"
    assert r_ur.json()["layer"] == "layer1_deterministic"


def test_universal_accessibility_actions_brightness_theme_and_zoom():
    """Brightness, theme/contrast, and text zoom commands resolve cleanly across screens."""
    client = APIClient()

    r_bright = client.post(
        "/api/v1/ai/route/",
        {"utterance": "dim screen", "screen": "NA_BALLOT", "language": "en"},
        format="json",
    )
    assert r_bright.status_code == 200
    assert r_bright.json()["mode"] == "ACTION"
    assert r_bright.json()["action"] == "TOGGLE_BRIGHTNESS"

    r_theme = client.post(
        "/api/v1/ai/route/",
        {"utterance": "change theme", "screen": "PRE_VOTING_LOGIN", "language": "en"},
        format="json",
    )
    assert r_theme.status_code == 200
    assert r_theme.json()["mode"] == "ACTION"
    assert r_theme.json()["action"] == "TOGGLE_CONTRAST"

    r_zoom = client.post(
        "/api/v1/ai/route/",
        {"utterance": "bigger text", "screen": "DASHBOARD", "language": "en"},
        format="json",
    )
    assert r_zoom.status_code == 200
    assert r_zoom.json()["mode"] == "ACTION"
    assert r_zoom.json()["action"] == "ZOOM_IN"




