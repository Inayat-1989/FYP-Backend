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


def test_previous_and_back_navigation_routing_on_ballot_vs_non_ballot_screens():
    """Issue #12: 'previous'/'پیچھے' routes to PREV_OPTION on ballot screens while 'back'/'واپس' stays BACK."""
    client = APIClient()

    for screen in ("NA_BALLOT", "PA_BALLOT"):
        for utterance in ("previous", "prev", "previous candidate", "previous option", "پچھلا", "پچھلے", "پیچھے", "peeche", "pichla", "اوپر"):
            resp = client.post(
                "/api/v1/ai/route/",
                {"utterance": utterance, "screen": screen, "language": "ur", "option_count": 5},
                format="json",
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["mode"] == "ACTION"
            assert body["action"] == "PREV_OPTION", f"Expected PREV_OPTION for {utterance!r} on {screen}"
            assert body["layer"] == "layer1_deterministic"

        for back_utterance in ("back", "go back", "return", "واپس", "واپس جائیں", "wapis"):
            resp = client.post(
                "/api/v1/ai/route/",
                {"utterance": back_utterance, "screen": screen, "language": "ur", "option_count": 5},
                format="json",
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["mode"] == "ACTION"
            assert body["action"] == "BACK", f"Expected BACK for {back_utterance!r} on {screen}"
            assert body["layer"] == "layer1_deterministic"

    # On non-ballot screens where PREV_OPTION is not allowed, 'previous' / 'پیچھے' cleanly fall back to BACK
    for screen in ("CONFIRMATION", "FINAL_REVIEW"):
        for utterance in ("previous", "پیچھے"):
            resp = client.post(
                "/api/v1/ai/route/",
                {"utterance": utterance, "screen": screen, "language": "ur"},
                format="json",
            )
            assert resp.status_code == 200
            assert resp.json()["action"] == "BACK"
            assert resp.json()["layer"] == "layer1_deterministic"


def test_layer1_options_1_to_25_en_ur_and_option_count_bounds():
    """Issue #17: Layer-1 SELECT_OPTION supports 1..25 in EN/UR words & digits, bounded by option_count."""
    client = APIClient()

    cases = [
        ("option 10", 12, 10),
        ("option ten", 12, 10),
        ("آپشن ۱۰", 12, 10),
        ("دسواں امیدوار", 12, 10),
        ("گیارہ", 15, 11),
        ("option twenty five", 25, 25),
        ("twenty third candidate", 25, 23),
        ("پچیسواں", 25, 25),
    ]
    for utterance, opt_count, expected_num in cases:
        resp = client.post(
            "/api/v1/ai/route/",
            {"utterance": utterance, "screen": "NA_BALLOT", "language": "ur", "option_count": opt_count},
            format="json",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["mode"] == "ACTION", f"Expected ACTION for {utterance!r}"
        assert body["action"] == "SELECT_OPTION"
        assert body["payload"]["option_number"] == expected_num
        assert body["layer"] == "layer1_deterministic"

    # Strictly bounded by option_count: option 10 / option ten MUST NOT select when option_count=9
    for oob_utterance in ("option 10", "option ten", "option twenty five"):
        resp = client.post(
            "/api/v1/ai/route/",
            {"utterance": oob_utterance, "screen": "NA_BALLOT", "language": "en", "option_count": 9},
            format="json",
        )
        assert resp.status_code == 200
        assert resp.json()["action"] != "SELECT_OPTION"


def test_layer1_urdu_english_transliteration_switches_language():
    """Issue #17: Chrome ur-PK transliteration 'انگلش' switches language to English in Layer 1."""
    client = APIClient()
    for utterance in ("انگلش", "انگلش میں بولیں"):
        resp = client.post(
            "/api/v1/ai/route/",
            {"utterance": utterance, "screen": "PRE_VOTING_LOGIN", "language": "ur"},
            format="json",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["mode"] == "ACTION"
        assert body["action"] == "SWITCH_LANGUAGE"
        assert body["payload"]["target_language"] == "en"
        assert body["layer"] == "layer1_deterministic"


def test_layer1_single_digit_cnic_and_layer3_enter_cnic_payload_normalization():
    """Issue #17: Single spoken CNIC digit resolves in Layer 1; Layer-3 {'digit': '5'} normalizes cleanly."""
    client = APIClient()

    for utterance in ("five", "5", "پانچ"):
        resp = client.post(
            "/api/v1/ai/route/",
            {"utterance": utterance, "screen": "PRE_VOTING_LOGIN", "language": "en"},
            format="json",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["mode"] == "ACTION"
        assert body["action"] == "ENTER_CNIC"
        assert body["payload"]["digits"] == "5"
        assert body["payload"]["cnic"] == "5"
        assert body["layer"] == "layer1_deterministic"

    # Ensure Urdu 'ایک ہندسہ' still triggers DELETE_LAST_DIGIT rather than ENTER_CNIC('1')
    del_resp = client.post(
        "/api/v1/ai/route/",
        {"utterance": "ایک ہندسہ مٹائیں", "screen": "PRE_VOTING_LOGIN", "language": "ur"},
        format="json",
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["action"] == "DELETE_LAST_DIGIT"

    # Layer-3 LLM returning {"digit": "5"} is normalized to {"digits": "5", "cnic": "5"}
    llm_digit_payload = json.dumps(
        {
            "mode": "ACTION",
            "action": "ENTER_CNIC",
            "payload": {"digit": "5"},
            "reply_en": "Added digit 5.",
            "reply_ur": "ہندسہ 5 درج کر دیا گیا۔",
            "confidence": 0.91,
        },
    )
    with (
        override_settings(AI_LLM_PROVIDER="gemini", GEMINI_API_KEY="AQ.FakeKey"),
        patch("ai_assistant.brain._call_provider_text", return_value=llm_digit_payload),
    ):
        l3_resp = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "please put five onto my identification box",
                "screen": "PRE_VOTING_LOGIN",
                "language": "en",
            },
            format="json",
        )
    assert l3_resp.status_code == 200
    l3_body = l3_resp.json()
    assert l3_body["mode"] == "ACTION"
    assert l3_body["action"] == "ENTER_CNIC"
    assert l3_body["payload"] == {"digits": "5", "cnic": "5"}
    assert l3_body["layer"] == "layer3_llm_gemini"


def test_chat_drawer_fast_paths_curated_faqs_while_routing_greetings_to_llm():
    """Issue #10: chat_drawer curated FAQs resolve in Layer 2 (<10ms, 0 LLM calls) while greetings/chitchat use LLM."""
    client = APIClient()
    llm_reply = json.dumps(
        {
            "mode": "ANSWER",
            "action": None,
            "payload": {},
            "reply_en": "Hello! I am doing well and ready to help you vote.",
            "reply_ur": "ہیلو! میں بالکل ٹھیک ہوں اور ووٹنگ میں آپ کی مدد کے لیے حاضر ہوں۔",
            "confidence": 0.96,
        },
    )

    with (
        override_settings(AI_LLM_PROVIDER="gemini", GEMINI_API_KEY="AQ.FakeKey"),
        patch("ai_assistant.brain._call_provider_text", return_value=llm_reply) as mock_llm,
    ):
        for faq_q, expected_topic in (
            ("Is my vote completely anonymous?", "privacy_anonymity"),
            ("کیا میرا ووٹ مکمل خفیہ رہتا ہے؟", "privacy_anonymity"),
            ("How do I cast my NA and PA votes?", "how_to_vote_na_pa"),
            ("What keyboard shortcuts can I use?", "keyboard_controls"),
        ):
            faq_resp = client.post(
                "/api/v1/ai/route/",
                {
                    "utterance": faq_q,
                    "screen": "PRE_VOTING_LOGIN",
                    "language": "en",
                    "source": "chat_drawer",
                },
                format="json",
            )
            assert faq_resp.status_code == 200
            faq_body = faq_resp.json()
            assert faq_body["mode"] == "ANSWER"
            assert faq_body["layer"] == "layer2_curated_rules"
            assert faq_body["topic_id"] == expected_topic
        assert mock_llm.call_count == 0

        # Greetings & Urdu chitchat MUST still go to Layer 3 LLM
        for greeting_q in ("hey there, how are you?", "السلام علیکم آپ کیسے ہیں؟"):
            greet_resp = client.post(
                "/api/v1/ai/route/",
                {
                    "utterance": greeting_q,
                    "screen": "PRE_VOTING_LOGIN",
                    "language": "ur",
                    "source": "chat_drawer",
                },
                format="json",
            )
            assert greet_resp.status_code == 200
            assert greet_resp.json()["layer"] == "layer3_llm_gemini"
        assert mock_llm.call_count == 2

        # Open-ended follow-up with conversation history MUST go to Layer 3 LLM
        followup_resp = client.post(
            "/api/v1/ai/route/",
            {
                "utterance": "Tell me more about ballot secrecy and anonymity",
                "screen": "PRE_VOTING_LOGIN",
                "language": "en",
                "source": "chat_drawer",
                "history": [{"role": "user", "text": "Is my vote completely anonymous?"}],
            },
            format="json",
        )
        assert followup_resp.status_code == 200
        assert followup_resp.json()["layer"] == "layer3_llm_gemini"
        assert mock_llm.call_count == 3


def test_gemini_35_thinking_config_ollama_ctx_4096_timeouts_and_zero_pii_error_logging(caplog):
    """Issue #10: Gemini 3.5 disables thinking + 512 tokens; Ollama uses num_ctx 4096/320; safe non-PII error logs."""
    import logging
    import urllib.error

    from ai_assistant.brain import _call_provider_text, _get_llm_timeouts, _post_json_request

    captured_bodies: list[dict[str, object]] = []

    def _capture_post(*, url: str, body: dict[str, object], **_kwargs):  # noqa: ARG001
        captured_bodies.append(body)
        if "generativelanguage" in url:
            return {"candidates": [{"content": {"parts": [{"text": '{"mode":"ANSWER"}'}]}}]}
        return {"message": {"content": '{"mode":"ANSWER"}'}}

    with (
        override_settings(
            GEMINI_API_KEY="AQ.FakeKey123",
            GEMINI_MODEL="gemini-3.5-flash-lite",
            OLLAMA_BASE_URL="http://ollama.local:11434",
            OLLAMA_MODEL="qwen2.5:1.5b",
        ),
        patch("ai_assistant.brain._post_json_request", side_effect=_capture_post),
    ):
        g_out = _call_provider_text(
            provider="gemini",
            system_prompt="sys",
            user_text="hello",
            recent_turns=[],
            json_mode=True,
        )
        o_out = _call_provider_text(
            provider="ollama",
            system_prompt="sys",
            user_text="hello",
            recent_turns=[],
            json_mode=True,
        )

    assert g_out == '{"mode":"ANSWER"}'
    assert o_out == '{"mode":"ANSWER"}'
    assert captured_bodies[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert captured_bodies[0]["generationConfig"]["maxOutputTokens"] == 512
    assert captured_bodies[1]["options"]["num_ctx"] == 4096
    assert captured_bodies[1]["options"]["num_predict"] == 320

    with (
        override_settings(GEMINI_API_KEY="AQ.FakeKey123", GEMINI_MODEL="gemini-2.5-flash"),
        patch("ai_assistant.brain._post_json_request", side_effect=_capture_post),
    ):
        _call_provider_text(provider="gemini", system_prompt="sys", user_text="hello", recent_turns=[], json_mode=True)
    assert captured_bodies[2]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    with override_settings(AI_LLM_PRIMARY_TIMEOUT_SECONDS=None, AI_LLM_FALLBACK_TIMEOUT_SECONDS=None):
        assert _get_llm_timeouts() == (5.0, 6.0)

    http_err = urllib.error.HTTPError(
        url="https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key=SECRET_KEY_LEAK",
        code=429,
        msg="Too Many Requests",
        hdrs=None,
        fp=None,
    )
    with (
        caplog.at_level(logging.WARNING, logger="ai_assistant.brain"),
        patch("urllib.request.urlopen", side_effect=http_err),
    ):
        res = _post_json_request(
            url="https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key=SECRET_KEY_LEAK",
            body={"voter_utterance": "3520212345671"},
            headers={"x-goog-api-key": "AQ.TOP_SECRET"},
        )
    assert res is None
    assert "AI provider request failed [host=generativelanguage.googleapis.com, status=429, err=HTTPError]" in caplog.text
    assert "SECRET_KEY_LEAK" not in caplog.text
    assert "AQ.TOP_SECRET" not in caplog.text
    assert "3520212345671" not in caplog.text


def test_legacy_ai_assistant_returns_bilingual_en_and_ur_and_grounding_docs_aligned():
    """Issue #17: /api/v1/ai/assistant/ always returns non-empty reply_en & clean Urdu reply_ur; speeds aligned."""
    from ai_assistant.brain import _is_clean_urdu_text, load_assistant_manual, load_voting_rules

    client = APIClient()
    captured: dict[str, object] = {}

    def _fake_bilingual_llm(*, system_prompt: str, json_mode: bool = False, **_kwargs):
        captured["system_prompt"] = system_prompt
        captured["json_mode"] = json_mode
        return json.dumps(
            {
                "reply_en": "Your vote is encrypted with blind signatures so nobody can trace your choice.",
                "reply_ur": "آپ کا ووٹ خفیہ دستخط سے محفوظ ہے تاکہ کوئی آپ کے انتخاب کا پتہ نہ لگا سکے۔",
            },
        )

    with (
        override_settings(AI_LLM_PROVIDER="gemini", GEMINI_API_KEY="AQ.FakeKey"),
        patch("ai_assistant.brain._call_provider_text", side_effect=_fake_bilingual_llm),
    ):
        resp = client.post(
            "/api/v1/ai/assistant/",
            {"question": "How is my vote kept secret?", "language": "en", "screen": "NA_BALLOT"},
            format="json",
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["reply_en"]
    assert body["reply_ur"]
    assert _is_clean_urdu_text(body["reply_ur"])
    assert body["reply"] == body["reply_en"]
    assert captured["json_mode"] is True
    assert "Wa-Alaikum-Assalam" in str(captured["system_prompt"])

    # Even if an LLM returns plain English text (non-JSON), reply_ur falls back cleanly to curated Urdu
    with (
        override_settings(AI_LLM_PROVIDER="gemini", GEMINI_API_KEY="AQ.FakeKey"),
        patch("ai_assistant.brain._call_provider_text", return_value="Your vote stays completely secret."),
    ):
        plain_resp = client.post(
            "/api/v1/ai/assistant/",
            {"question": "How is my vote kept secret?", "language": "en", "screen": "NA_BALLOT"},
            format="json",
        )
    assert plain_resp.status_code == 200
    plain_body = plain_resp.json()
    assert plain_body["reply_en"] == "Your vote stays completely secret."
    assert plain_body["reply_ur"]
    assert _is_clean_urdu_text(plain_body["reply_ur"])

    # Grounding docs must document exact speech speeds (0.5x, 0.75x, 1x, 1.12x, 1.5x, 2x)
    manual = load_assistant_manual()
    rules_text = json.dumps(load_voting_rules(), ensure_ascii=False)
    for speed in ("0.5x", "0.75x", "1x", "1.12x", "1.5x", "2x"):
        assert speed in manual
        assert speed in rules_text
    for shortcut in ("`B`", "`-` / `+`", "`M`", "`Alt+B`", "Speaker Echo-Safe"):
        assert shortcut in manual


def test_tts_resilience_bilingual_503_and_error_catalog_completeness(tmp_path):
    """TTS failure returns structured bilingual 503 with non-blank TimeoutError log; error catalog has Urdu for all codes."""
    from ai_assistant.brain import _is_clean_urdu_text
    from core.exceptions import BILINGUAL_ERROR_CATALOG
    from core.throttling import VoterTtsThrottle
    from voters import views as voter_views

    assert voter_views.TTS_ATTEMPT_TIMEOUT_SECONDS >= 15.0
    assert len(voter_views.TTS_RETRY_DELAYS) >= 3
    assert VoterTtsThrottle.default_rate == "240/minute"

    required_codes = (
        "BOTH_VOTES_ALREADY_CAST",
        "CITIZEN_CIVIL_STATUS_INACTIVE",
        "CNIC_REQUIRED",
        "BIOMETRIC_CREDENTIAL_NOT_FOUND",
        "BIOMETRIC_CREDENTIAL_REQUIRED",
        "BIOMETRIC_ASSERTION_FAILED",
        "WEBAUTHN_ASSERTION_FAILED",
        "BIOMETRIC_REPLAY_DETECTED",
        "BALLOT_TOKEN_REPLAY",
        "CANDIDATE_CONSTITUENCY_MISMATCH",
        "TTS_SYNTHESIS_UNAVAILABLE",
        "EMPTY_AUDIO",
        "AUDIO_TOO_LARGE",
    )
    for code in required_codes:
        assert code in BILINGUAL_ERROR_CATALOG, f"Missing {code} in BILINGUAL_ERROR_CATALOG"
        en_msg, ur_msg = BILINGUAL_ERROR_CATALOG[code]
        assert en_msg.strip()
        assert ur_msg.strip()
        assert _is_clean_urdu_text(ur_msg)

    async def _always_timeout(*, text: str, voice: str, rate: str) -> bytes:
        raise TimeoutError

    client = APIClient()
    with (
        override_settings(MEDIA_ROOT=str(tmp_path)),
        patch.object(voter_views, "TTS_RETRY_DELAYS", (0.0,)),
        patch.object(voter_views, "_synthesize_edge_tts_bytes", side_effect=_always_timeout),
        patch.object(voter_views.logger, "warning") as mock_warn,
    ):
        resp = client.post(
            "/api/v1/voters/auth/tts/",
            {"text": "ٹیسٹ آواز", "lang": "ur"},
            format="json",
        )
    assert resp.status_code == 503
    err = resp.json()["error"]
    assert err["code"] == "TTS_SYNTHESIS_UNAVAILABLE"
    assert "TimeoutError" in err["message"]
    assert err["accessible_message_en"]
    assert _is_clean_urdu_text(err["accessible_message_ur"])
    assert mock_warn.called
    assert any("TimeoutError" in str(arg) for call in mock_warn.call_args_list for arg in call.args)






