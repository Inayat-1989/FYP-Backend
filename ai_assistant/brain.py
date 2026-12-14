import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings

CONTEXT_DIR = Path(__file__).resolve().parent / "context"

OPTION_WORD_MAP: dict[str, int] = {
    "1": 1,
    "one": 1,
    "first": 1,
    "ایک": 1,
    "پہلا": 1,
    "پہلے": 1,
    "۱": 1,
    "2": 2,
    "two": 2,
    "second": 2,
    "دو": 2,
    "دوسرا": 2,
    "دوسرے": 2,
    "۲": 2,
    "3": 3,
    "three": 3,
    "third": 3,
    "تین": 3,
    "تیسرا": 3,
    "تیسرے": 3,
    "۳": 3,
    "4": 4,
    "four": 4,
    "fourth": 4,
    "چار": 4,
    "چوتھا": 4,
    "۴": 4,
    "5": 5,
    "five": 5,
    "fifth": 5,
    "پانچ": 5,
    "پانچواں": 5,
    "۵": 5,
    "6": 6,
    "six": 6,
    "sixth": 6,
    "چھ": 6,
    "۶": 6,
    "7": 7,
    "seven": 7,
    "seventh": 7,
    "سات": 7,
    "۷": 7,
    "8": 8,
    "eight": 8,
    "eighth": 8,
    "آٹھ": 8,
    "۸": 8,
    "9": 9,
    "nine": 9,
    "ninth": 9,
    "نو": 9,
    "۹": 9,
}

URDU_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")

PARTISAN_PATTERNS = [
    r"\bwho\s+should\s+i\s+vote",
    r"\bwhich\s+(candidate|party)\s+(is\s+best|should\s+i|is\s+better)",
    r"\bbest\s+(candidate|party|leader)",
    r"\brecommend\s+a?\s*(candidate|party)",
    r"\bsupport\s+which\s+party",
    r"کس\s+کو\s+ووٹ",
    r"کون\s+سا\s+امیدوار\s+(اچھا|بہتر)",
    r"کون\s+سی\s+پارٹی\s+(اچھی|بہتر)",
    r"کس\s+پارٹی\s+کو\s+ووٹ",
    r"بہترین\s+(امیدوار|پارٹی)",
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
            ("repeat", "again", "دوبارہ", "پھر"),
            "REPEAT",
            0.95,
            "Repeating instructions.",
            "ہدایات دوبارہ سنائی جا رہی ہیں۔",
        ),
        (
            ("cancel", "clear", "مٹائیں", "صاف", "منسوخ"),
            "CANCEL_CLEAR" if screen == "PRE_VOTING_LOGIN" else "BACK",
            0.94,
            "Cancelled.",
            "منسوخ کر دیا گیا۔",
        ),
        (("back", "previous", "واپس", "پیچھے"), "BACK", 0.94, "Going back.", "واپس جایا جا رہا ہے۔"),
        (
            ("next", "scroll", "آگے", "اگلا"),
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

    if any(w in tokens for w in ("yes", "confirm", "approve", "ok", "ہاں", "منظور", "تصدیق")) or "جی ہاں" in lower:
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


def answer_scoped_voting_question(*, question: str, language: str = "ur") -> dict[str, Any]:
    """Always-on scoped bilingual voting assistant grounded in voting_rules.json (ADR-021 / US-017)."""
    rules = load_voting_rules()
    cleaned = question.strip()
    lower = cleaned.lower()

    for pattern in PARTISAN_PATTERNS:
        if re.search(pattern, lower):
            refusal = rules["partisan_refusal"]
            return {
                "reply_en": refusal["en"],
                "reply_ur": refusal["ur"],
                "reply": refusal["ur"] if language == "ur" else refusal["en"],
                "topic_id": "partisan_refusal",
                "refused_partisan": True,
                "grounded": True,
                "provider": get_ai_brain_provider(),
            }

    best_topic = None
    best_hits = 0
    for topic in rules["topics"]:
        hits = sum(1 for kw in topic["keywords"] if kw in lower)
        if hits > best_hits:
            best_hits = hits
            best_topic = topic

    if best_topic is not None and best_hits > 0:
        return {
            "reply_en": best_topic["en"],
            "reply_ur": best_topic["ur"],
            "reply": best_topic["ur"] if language == "ur" else best_topic["en"],
            "topic_id": best_topic["id"],
            "refused_partisan": False,
            "grounded": True,
            "provider": get_ai_brain_provider(),
        }

    oos = rules["out_of_scope"]
    return {
        "reply_en": oos["en"],
        "reply_ur": oos["ur"],
        "reply": oos["ur"] if language == "ur" else oos["en"],
        "topic_id": "out_of_scope",
        "refused_partisan": False,
        "grounded": True,
        "provider": get_ai_brain_provider(),
    }
