import json
import os
import re
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings

CONTEXT_DIR = Path(__file__).resolve().parent / "context"

OPTION_WORD_MAP: dict[str, int] = {
    "1": 1,
    "one": 1,
    "first": 1,
    "aik": 1,
    "ek": 1,
    "pehla": 1,
    "ایک": 1,
    "پہلا": 1,
    "پہلے": 1,
    "۱": 1,
    "2": 2,
    "two": 2,
    "second": 2,
    "do": 2,
    "doosra": 2,
    "دو": 2,
    "دوسرا": 2,
    "دوسرے": 2,
    "۲": 2,
    "3": 3,
    "three": 3,
    "third": 3,
    "teen": 3,
    "teesra": 3,
    "تین": 3,
    "تیسرا": 3,
    "تیسرے": 3,
    "۳": 3,
    "4": 4,
    "four": 4,
    "fourth": 4,
    "chaar": 4,
    "chotha": 4,
    "چار": 4,
    "چوتھا": 4,
    "۴": 4,
    "5": 5,
    "five": 5,
    "fifth": 5,
    "paanch": 5,
    "پانچ": 5,
    "پانچواں": 5,
    "۵": 5,
    "6": 6,
    "six": 6,
    "sixth": 6,
    "chay": 6,
    "چھ": 6,
    "۶": 6,
    "7": 7,
    "seven": 7,
    "seventh": 7,
    "saat": 7,
    "سات": 7,
    "۷": 7,
    "8": 8,
    "eight": 8,
    "eighth": 8,
    "aath": 8,
    "آٹھ": 8,
    "۸": 8,
    "9": 9,
    "nine": 9,
    "ninth": 9,
    "nau": 9,
    "نو": 9,
    "۹": 9,
}

URDU_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")

PARTISAN_PATTERNS = [
    r"\bwho\s+should\s+i\s+vote",
    r"\bwhom\s+should\s+i\s+vote",
    r"\bwhich\s+(candidate|party|leader)\s+(is\s+best|should\s+i|is\s+better|to\s+vote)",
    r"\bbest\s+(candidate|party|leader)",
    r"\brecommend\s+a?\s*(candidate|party|leader)",
    r"\bsupport\s+which\s+party",
    r"\bshould\s+i\s+vote\s+for\s+",
    r"\bkis\s+(ko|party|candidate|umeedwar)\s+(ko\s+)?vote",
    r"\bkaun\s*(sa|si)?\s*(party|candidate|umeedwar)\s+(acha|behtar|best)",
    r"کس\s+کو\s+ووٹ",
    r"کون\s+سا\s+امیدوار\s+(اچھا|بہتر)",
    r"کون\s+سی\s+پارٹی\s+(اچھی|بہتر)",
    r"کس\s+پارٹی\s+کو\s+ووٹ",
    r"بہترین\s+(امیدوار|پارٹی)",
    r"کسے\s+ووٹ\s+دوں",
]

CURRENT_SCREEN_PATTERNS = [
    r"\bwhere\s+am\s+i\b",
    r"\bwhat\s+(do|should)\s+i\s+do\s*(now|next|here)?\b",
    r"\bwhat\s+is\s+(this|the\s+next)\s+(screen|page|step)\b",
    r"\bexplain\s+this\s+(screen|page|step)\b",
    r"\bnext\s+step\b",
    r"\bab\s+kya\s+kar(un|na|ein)\b",
    r"\baagay\s+kya\b",
    r"اب\s+کیا\s+کروں",
    r"آگے\s+کیا\s+کرنا",
    r"یہ\s+کون\s+سی\s+اسکرین",
    r"اگلا\s+مرحلہ",
]


@lru_cache(maxsize=1)
def load_screen_policies() -> dict[str, Any]:
    return json.loads((CONTEXT_DIR / "screen_policies.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def load_voting_rules() -> dict[str, Any]:
    return json.loads((CONTEXT_DIR / "voting_rules.json").read_text(encoding="utf-8"))


def get_ai_brain_provider() -> str:
    return (getattr(settings, "AI_BRAIN_PROVIDER", "deterministic") or "deterministic").strip().lower()


CNIC_DIGIT_LENGTH = 13
MIN_ACTION_CONFIDENCE = 0.65
MIN_SUBSTRING_KEYWORD_LEN = 4


def _extract_cnic_digits(text: str) -> str | None:
    ascii_text = text.translate(URDU_DIGIT_TRANSLATION)
    digits = re.sub(r"\D", "", ascii_text)
    if len(digits) == CNIC_DIGIT_LENGTH:
        return digits
    return None


def _constrain_action(
    screen: str,
    action: str,
    payload: dict[str, Any],
    confidence: float,
    lang: str,
) -> dict[str, Any]:
    policies = load_screen_policies()
    screen_cfg = policies.get(screen) or policies["PRE_VOTING_LOGIN"]
    allowed = set(screen_cfg["allowed_actions"])
    if action not in allowed or confidence < MIN_ACTION_CONFIDENCE:
        clarify_en = "I did not clearly catch that command. Please repeat or use the keyboard buttons."
        clarify_ur = "مجھے آپ کی بات واضح سمجھ نہیں آئی۔ براہ کرم دوبارہ بولیں یا کی بورڈ بٹن استعمال کریں۔"
        return {
            "action": "CLARIFY",
            "payload": {},
            "confidence": round(min(confidence, 0.5), 2),
            "tier": "deterministic_fast_path",
            "spoken_feedback_en": clarify_en,
            "spoken_feedback_ur": clarify_ur,
            "language": lang,
        }
    return {
        "action": action,
        "payload": payload,
        "confidence": round(confidence, 2),
        "tier": "deterministic_fast_path",
        "language": lang,
    }


def _match_navigation_intent(
    *,
    tokens: list[str],
    lower: str,
    screen: str,
    language: str,
) -> dict[str, Any] | None:
    nav_rules: list[tuple[tuple[str, ...], str, float, str, str]] = [
        (
            ("repeat", "again", "dobara", "دوبارہ", "پھر"),
            "REPEAT",
            0.95,
            "Repeating instructions.",
            "ہدایات دوبارہ سنائی جا رہی ہیں۔",
        ),
        (
            ("cancel", "clear", "mitao", "saaf", "مٹائیں", "صاف", "منسوخ"),
            "CANCEL_CLEAR" if screen == "PRE_VOTING_LOGIN" else "BACK",
            0.94,
            "Cancelled.",
            "منسوخ کر دیا گیا۔",
        ),
        (("back", "previous", "wapis", "peeche", "واپس", "پیچھے"), "BACK", 0.94, "Going back.", "واپس جایا جا رہا ہے۔"),
        (
            ("next", "scroll", "agla", "aage", "آگے", "اگلا"),
            "NEXT_OPTION",
            0.93,
            "Moving to the next option.",
            "اگلے اختیار پر جایا جا رہا ہے۔",
        ),
    ]
    for keywords, action, conf, en_fb, ur_fb in nav_rules:
        if any(w in tokens for w in keywords):
            res = _constrain_action(screen, action, {}, conf, language)
            res["spoken_feedback_en"] = en_fb
            res["spoken_feedback_ur"] = ur_fb
            return res

    confirm_words = ("yes", "confirm", "approve", "ok", "haan", "ji", "ہاں", "منظور", "تصدیق")
    if any(w in tokens for w in confirm_words) or "جی ہاں" in lower:
        res = _constrain_action(screen, "CONFIRM", {}, 0.95, language)
        res["spoken_feedback_en"] = "Confirmed."
        res["spoken_feedback_ur"] = "تصدیق کر دی گئی ہے۔"
        return res
    return None


def interpret_voter_utterance(
    *,
    utterance: str,
    screen: str,
    language: str = "ur",
    option_count: int = 9,
) -> dict[str, Any]:
    """Tier-1 <5ms Bilingual EN+UR Deterministic Fast-Path + Constrained Policy Gate (ADR-021)."""
    raw = utterance.strip()
    lower = raw.lower()
    tokens = [t.strip(".,!؟?۔") for t in re.split(r"\s+", lower) if t.strip(".,!؟?۔")]

    if any(w in tokens for w in ("chatbot", "madad", "help", "مدد", "چیٹ")) or lower.startswith("hey "):
        res = _constrain_action(screen, "OPEN_CHATBOT", {}, 0.96, language)
        res["spoken_feedback_en"] = "Opening the voting help assistant. Ask your question."
        res["spoken_feedback_ur"] = "ووٹنگ مددگار کھولا جا رہا ہے۔ براہ کرم اپنا سوال پوچھیں۔"
        return res

    if any(w in tokens for w in ("english", "انگریزی")):
        res = _constrain_action(screen, "SWITCH_LANGUAGE", {"target_language": "en"}, 0.97, "en")
        res["spoken_feedback_en"] = "Language switched to English."
        res["spoken_feedback_ur"] = "زبان انگریزی منتخب کر لی گئی ہے۔"
        return res
    if any(w in tokens for w in ("urdu", "اردو")):
        res = _constrain_action(screen, "SWITCH_LANGUAGE", {"target_language": "ur"}, 0.97, "ur")
        res["spoken_feedback_en"] = "Language switched to Urdu."
        res["spoken_feedback_ur"] = "زبان اردو منتخب کر لی گئی ہے۔"
        return res

    cnic = _extract_cnic_digits(raw)
    if cnic and screen == "PRE_VOTING_LOGIN":
        res = _constrain_action(screen, "ENTER_CNIC", {"cnic": cnic}, 0.98, language)
        res["spoken_feedback_en"] = "13-digit CNIC captured. Press Enter or say confirm to continue."
        res["spoken_feedback_ur"] = "تیرہ ہندسوں کا شناختی کارڈ نمبر درج ہو گیا۔ تصدیق کے لیے انٹر دبائیں یا ہاں بولیں۔"
        return res

    nav_match = _match_navigation_intent(tokens=tokens, lower=lower, screen=screen, language=language)
    if nav_match is not None:
        return nav_match

    if screen in {"NA_BALLOT", "PA_BALLOT"}:
        for tok in tokens:
            opt_num = OPTION_WORD_MAP.get(tok)
            if opt_num is not None and 1 <= opt_num <= option_count:
                res = _constrain_action(screen, "SELECT_OPTION", {"option_number": opt_num}, 0.96, language)
                res["spoken_feedback_en"] = f"Selected option {opt_num}. Listen to read-back and confirm."
                res["spoken_feedback_ur"] = f"آپشن {opt_num} منتخب کیا گیا ہے۔ براہ کرم دوبارہ سن کر تصدیق کریں۔"
                return res

    return _constrain_action(screen, "CLARIFY", {}, 0.35, language)


def _build_llm_system_prompt(rules: dict[str, Any], *, screen: str, language: str) -> str:
    lang_name = "natural Pakistani Urdu (اردو)" if language == "ur" else "clear, concise English"
    screen_hint = (rules.get("screen_guidance", {}).get(screen) or {}).get("en", "")
    return (
        "You are the official Neutral Voting Help Assistant for the Pakistan Accessible E-Voting System "
        "for visually impaired voters.\n"
        f"System Context: {rules.get('system_context_summary', '')}\n"
        f"Voter's Current Screen ({screen}): {screen_hint}\n"
        "Strict Rules:\n"
        "1. Be warm, conversational, clear, and concise (2-4 short sentences ideal for headphone TTS).\n"
        f"2. Reply in {lang_name}.\n"
        "3. Stay strictly within the context of this E-Voting System, its accessibility features, "
        "procedures, security/privacy, and troubleshooting. Politely redirect unrelated topics back to voting.\n"
        "4. NEVER recommend, endorse, criticize, or discuss the merits of any political candidate or party.\n"
        "5. Never ask the voter who they voted for or plan to vote for.\n"
        "6. Output plain spoken text only (no markdown bullets, no asterisks, no internal codes like ADR-012)."
    )


def _try_llm_assistant_reply(
    *,
    provider: str,
    question: str,
    language: str,
    screen: str,
    history: list[dict[str, str]],
    rules: dict[str, Any],
) -> str | None:
    """Attempt Tier-2 conversational reply via Ollama or Gemini when explicitly configured via .env."""
    system_prompt = _build_llm_system_prompt(rules, screen=screen, language=language)
    recent_turns = history[-6:]

    if provider == "ollama":
        base_url = (
            getattr(settings, "OLLAMA_BASE_URL", None)
            or os.environ.get("OLLAMA_BASE_URL", "http://host.docker.internal:11434")
        ).rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            return None
        model = getattr(settings, "OLLAMA_MODEL", None) or os.environ.get("OLLAMA_MODEL", "qwen2.5:1.5b")
        messages = [{"role": "system", "content": system_prompt}]
        messages.extend({"role": turn["role"], "content": turn["text"]} for turn in recent_turns)
        messages.append({"role": "user", "content": question})
        payload = json.dumps({"model": model, "messages": messages, "stream": False}).encode("utf-8")
        req = urllib.request.Request(  # noqa: S310
            f"{base_url}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:  # noqa: S310
                data = json.loads(resp.read().decode("utf-8"))
                content = (data.get("message") or {}).get("content", "").strip()
                return content or None
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None

    if provider == "gemini":
        api_key = getattr(settings, "GEMINI_API_KEY", None) or os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            return None
        model = getattr(settings, "GEMINI_MODEL", None) or os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")
        contents = [
            {"role": "model" if turn["role"] == "assistant" else "user", "parts": [{"text": turn["text"]}]}
            for turn in recent_turns
        ]
        contents.append({"role": "user", "parts": [{"text": question}]})
        body = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 240},
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(  # noqa: S310
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:  # noqa: S310
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if candidates:
                    parts = (candidates[0].get("content") or {}).get("parts") or []
                    text = "".join(p.get("text", "") for p in parts).strip()
                    return text or None
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None

    return None


def _score_topic_match(lower: str, tokens: set[str], keywords: list[str]) -> float:
    score = 0.0
    for kw in keywords:
        kw_lower = kw.lower().strip()
        if not kw_lower:
            continue
        if " " in kw_lower:
            if kw_lower in lower:
                score += 3.0
        elif kw_lower in tokens:
            score += 2.0
        elif len(kw_lower) >= MIN_SUBSTRING_KEYWORD_LEN and kw_lower in lower:
            score += 1.0
    return score


def _build_bilingual_reply(
    *,
    en: str,
    ur: str,
    language: str,
    topic_id: str,
    provider: str,
    refused_partisan: bool = False,
) -> dict[str, Any]:
    return {
        "reply_en": en,
        "reply_ur": ur,
        "reply": ur if language == "ur" else en,
        "topic_id": topic_id,
        "refused_partisan": refused_partisan,
        "grounded": True,
        "provider": provider,
    }


def _find_best_topic(lower: str, tokens: set[str], topics: list[dict[str, Any]]) -> dict[str, Any] | None:
    best_topic = None
    best_score = 0.0
    for topic in topics:
        score = _score_topic_match(lower, tokens, topic["keywords"])
        if score > best_score:
            best_score = score
            best_topic = topic
    return best_topic if best_score >= 1.0 else None


def answer_scoped_voting_question(
    *,
    question: str,
    language: str = "ur",
    screen: str = "PRE_VOTING_LOGIN",
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Context-aware, neutral bilingual voting assistant (ADR-021 / US-017). Zero DB logging."""
    rules = load_voting_rules()
    cleaned = question.strip()
    lower = cleaned.lower()
    tokens = {t.strip(".,!؟?۔'\"") for t in re.split(r"\s+", lower) if t.strip(".,!؟?۔'\"")}
    provider = get_ai_brain_provider()
    turns = history or []

    # 1. Strict Partisan Refusal Guard (always checked FIRST, even before any LLM call)
    if any(re.search(pattern, lower) for pattern in PARTISAN_PATTERNS):
        refusal = rules["partisan_refusal"]
        return _build_bilingual_reply(
            en=refusal["en"],
            ur=refusal["ur"],
            language=language,
            topic_id="partisan_refusal",
            provider=provider,
            refused_partisan=True,
        )

    # 2. Tier-2 LLM provider (ollama / gemini) when configured & reachable
    if provider in {"ollama", "gemini"}:
        llm_reply = _try_llm_assistant_reply(
            provider=provider,
            question=cleaned,
            language=language,
            screen=screen,
            history=turns,
            rules=rules,
        )
        if llm_reply:
            return _build_bilingual_reply(
                en=llm_reply if language == "en" else "",
                ur=llm_reply if language == "ur" else "",
                language=language,
                topic_id="conversational_llm",
                provider=provider,
            )

    # 3. Screen-aware contextual guidance ("where am I?", "what do I do next?")
    screen_cfg = rules.get("screen_guidance", {}).get(screen) or rules["screen_guidance"]["PRE_VOTING_LOGIN"]
    if any(re.search(pattern, lower) for pattern in CURRENT_SCREEN_PATTERNS):
        return _build_bilingual_reply(
            en=screen_cfg["en"],
            ur=screen_cfg["ur"],
            language=language,
            topic_id=f"screen_guidance_{screen.lower()}",
            provider=provider,
        )

    # 4. Weighted multi-topic bilingual (EN + UR + Roman Urdu) knowledge graph scoring
    best_topic = _find_best_topic(lower, tokens, rules["topics"])
    if best_topic is not None:
        return _build_bilingual_reply(
            en=best_topic["en"],
            ur=best_topic["ur"],
            language=language,
            topic_id=best_topic["id"],
            provider=provider,
        )

    # 5. Follow-up conversational continuity
    followup_words = ("more", "explain", "detail", "elaborate", "why", "aur", "مزید", "تفصیل", "کیوں")
    if turns and any(phrase in lower for phrase in followup_words):
        return _build_bilingual_reply(
            en=screen_cfg["en"],
            ur=screen_cfg["ur"],
            language=language,
            topic_id="contextual_followup",
            provider=provider,
        )

    # 6. Friendly scoped fallback
    oos = rules["out_of_scope"]
    return _build_bilingual_reply(
        en=oos["en"],
        ur=oos["ur"],
        language=language,
        topic_id="out_of_scope",
        provider=provider,
    )
