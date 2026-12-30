import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)

CONTEXT_DIR = Path(__file__).resolve().parent / "context"
MAX_BALLOT_OPTIONS = 25

OPTION_COMPOUND_WORD_MAP: dict[str, int] = {
    "twenty one": 21,
    "twenty first": 21,
    "twenty two": 22,
    "twenty second": 22,
    "twenty three": 23,
    "twenty third": 23,
    "twenty four": 24,
    "twenty fourth": 24,
    "twenty five": 25,
    "twenty fifth": 25,
}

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
    "چوتھے": 4,
    "۴": 4,
    "5": 5,
    "five": 5,
    "fifth": 5,
    "paanch": 5,
    "پانچ": 5,
    "پانچواں": 5,
    "پانچویں": 5,
    "۵": 5,
    "6": 6,
    "six": 6,
    "sixth": 6,
    "chay": 6,
    "چھ": 6,
    "چھٹا": 6,
    "چھٹے": 6,
    "۶": 6,
    "7": 7,
    "seven": 7,
    "seventh": 7,
    "saat": 7,
    "سات": 7,
    "ساتواں": 7,
    "ساتویں": 7,
    "۷": 7,
    "8": 8,
    "eight": 8,
    "eighth": 8,
    "aath": 8,
    "آٹھ": 8,
    "آٹھواں": 8,
    "آٹھویں": 8,
    "۸": 8,
    "9": 9,
    "nine": 9,
    "ninth": 9,
    "nau": 9,
    "نو": 9,
    "نواں": 9,
    "نویں": 9,
    "۹": 9,
    "10": 10,
    "ten": 10,
    "tenth": 10,
    "das": 10,
    "daswan": 10,
    "دس": 10,
    "دسواں": 10,
    "دسویں": 10,
    "۱۰": 10,
    "11": 11,
    "eleven": 11,
    "eleventh": 11,
    "gyarah": 11,
    "giyarah": 11,
    "گیارہ": 11,
    "گیارہواں": 11,
    "گیارہویں": 11,
    "۱۱": 11,
    "12": 12,
    "twelve": 12,
    "twelfth": 12,
    "barah": 12,
    "بارہ": 12,
    "بارہواں": 12,
    "بارہویں": 12,
    "۱۲": 12,
    "13": 13,
    "thirteen": 13,
    "thirteenth": 13,
    "terah": 13,
    "تیرہ": 13,
    "تیرہواں": 13,
    "تیرہویں": 13,
    "۱۳": 13,
    "14": 14,
    "fourteen": 14,
    "fourteenth": 14,
    "chaudah": 14,
    "چودہ": 14,
    "چودہواں": 14,
    "چودہویں": 14,
    "۱۴": 14,
    "15": 15,
    "fifteen": 15,
    "fifteenth": 15,
    "pandrah": 15,
    "پندرہ": 15,
    "پندرہواں": 15,
    "پندرہویں": 15,
    "۱۵": 15,
    "16": 16,
    "sixteen": 16,
    "sixteenth": 16,
    "solah": 16,
    "سولہ": 16,
    "سولہواں": 16,
    "سولہویں": 16,
    "۱۶": 16,
    "17": 17,
    "seventeen": 17,
    "seventeenth": 17,
    "satrah": 17,
    "سترہ": 17,
    "سترہواں": 17,
    "سترہویں": 17,
    "۱۷": 17,
    "18": 18,
    "eighteen": 18,
    "eighteenth": 18,
    "atharah": 18,
    "اٹھارہ": 18,
    "اٹھارہواں": 18,
    "اٹھارہویں": 18,
    "۱۸": 18,
    "19": 19,
    "nineteen": 19,
    "nineteenth": 19,
    "unnees": 19,
    "unees": 19,
    "انیس": 19,
    "انیسواں": 19,
    "انیسویں": 19,
    "۱۹": 19,
    "20": 20,
    "twenty": 20,
    "twentieth": 20,
    "bees": 20,
    "بیس": 20,
    "بیسواں": 20,
    "بیسویں": 20,
    "۲۰": 20,
    "21": 21,
    "twenty-one": 21,
    "twenty-first": 21,
    "ikkees": 21,
    "ekees": 21,
    "اکیس": 21,
    "اکیسواں": 21,
    "اکیسویں": 21,
    "۲۱": 21,
    "22": 22,
    "twenty-two": 22,
    "twenty-second": 22,
    "baees": 22,
    "بائیس": 22,
    "بائیسواں": 22,
    "بائیسویں": 22,
    "۲۲": 22,
    "23": 23,
    "twenty-three": 23,
    "twenty-third": 23,
    "taees": 23,
    "تئیس": 23,
    "تئیسواں": 23,
    "تئیسویں": 23,
    "۲۳": 23,
    "24": 24,
    "twenty-four": 24,
    "twenty-fourth": 24,
    "chaubees": 24,
    "چوبیس": 24,
    "چوبیسواں": 24,
    "چوبیسویں": 24,
    "۲۴": 24,
    "25": 25,
    "twenty-five": 25,
    "twenty-fifth": 25,
    "pachees": 25,
    "پچیس": 25,
    "پچیسواں": 25,
    "پچیسویں": 25,
    "۲۵": 25,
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


@lru_cache(maxsize=1)
def load_assistant_manual() -> str:
    manual_path = CONTEXT_DIR / "booth_assistant_manual.md"
    if manual_path.exists():
        return manual_path.read_text(encoding="utf-8").strip()
    return ""


def get_ai_brain_provider() -> str:
    llm = (getattr(settings, "AI_LLM_PROVIDER", None) or os.environ.get("AI_LLM_PROVIDER", "") or "").strip().lower()
    if llm and llm != "none":
        return llm
    return (getattr(settings, "AI_BRAIN_PROVIDER", "deterministic") or "deterministic").strip().lower()


def get_active_llm_provider() -> str:
    """Return configured Layer-3 primary LLM provider ('gemini' | 'openai' | 'ollama' | 'none')."""
    provider = get_ai_brain_provider()
    if provider in {"gemini", "openai", "ollama"}:
        return provider
    return "none"


def get_fallback_llm_provider() -> str:
    """Return configured Layer-3 automatic failover provider ('ollama' | 'openai' | 'gemini' | 'none')."""
    raw = (
        getattr(settings, "AI_LLM_FALLBACK_PROVIDER", None)
        or os.environ.get("AI_LLM_FALLBACK_PROVIDER", "none")
        or "none"
    ).strip().lower()
    primary = get_active_llm_provider()
    if raw in {"gemini", "openai", "ollama"} and raw != primary:
        return raw
    return "none"


CNIC_DIGIT_LENGTH = 13
MIN_PARTIAL_CNIC_DIGITS = 1
LEGACY_MIN_PARTIAL_CNIC_DIGITS = 2
MIN_ACTION_CONFIDENCE = 0.65
MIN_SUBSTRING_KEYWORD_LEN = 4
STRONG_TOPIC_MATCH_SCORE = 3.0
SOFT_TOPIC_MATCH_SCORE = 1.0
DEFAULT_LLM_PRIMARY_TIMEOUT_SECONDS = 5.0
DEFAULT_LLM_FALLBACK_TIMEOUT_SECONDS = 6.0

AMBIGUOUS_SINGLE_DIGIT_HOMOPHONES = frozenset({"oh", "to", "for"})

CHAT_DRAWER_NON_FAQ_TOPICS = frozenset(
    {"greeting", "capabilities_help", "gratitude_goodbye", "out_of_scope", "screen_help"},
)

FOLLOWUP_HISTORY_CUES = (
    "more",
    "detail",
    "elaborate",
    "further",
    "again",
    "simpler",
    "explain",
    "what about",
    "aur",
    "مزید",
    "تفصیل",
    "دوبارہ",
    "اور بتائیں",
)

QUESTION_PREFIXES = (
    "how ",
    "what ",
    "why ",
    "where ",
    "who ",
    "when ",
    "which ",
    "can i ",
    "is my ",
    "is the ",
    "is this ",
    "do i ",
    "does ",
    "کیا ",
    "کیسے ",
    "کہاں ",
    "کیوں ",
    "کون ",
)

SPOKEN_DIGIT_WORDS: dict[str, str] = {
    "0": "0",
    "zero": "0",
    "oh": "0",
    "sifr": "0",
    "sifar": "0",
    "صفر": "0",
    "1": "1",
    "one": "1",
    "aik": "1",
    "ek": "1",
    "ایک": "1",
    "2": "2",
    "two": "2",
    "to": "2",
    "do": "2",
    "دو": "2",
    "3": "3",
    "three": "3",
    "teen": "3",
    "تین": "3",
    "4": "4",
    "four": "4",
    "for": "4",
    "chaar": "4",
    "char": "4",
    "چار": "4",
    "5": "5",
    "five": "5",
    "paanch": "5",
    "panch": "5",
    "پانچ": "5",
    "6": "6",
    "six": "6",
    "chay": "6",
    "che": "6",
    "چھ": "6",
    "7": "7",
    "seven": "7",
    "saat": "7",
    "sat": "7",
    "سات": "7",
    "8": "8",
    "eight": "8",
    "aath": "8",
    "ath": "8",
    "آٹھ": "8",
    "9": "9",
    "nine": "9",
    "nau": "9",
    "نو": "9",
}

DIGIT_FILLER_WORDS = frozenset(
    {"enter", "type", "add", "number", "digit", "digits", "cnic", "my", "is", "dash", "نمبر", "ہندسہ", "درج", "لکھیں"},
)


def _extract_cnic_digits(text: str, *, min_digits: int = MIN_PARTIAL_CNIC_DIGITS) -> str | None:
    """Extract 1..13 spoken or numeric CNIC digits (supports ASCII, Urdu numerals, EN & UR digit words)."""
    ascii_text = text.translate(URDU_DIGIT_TRANSLATION).lower()
    raw_tokens = [t.strip(".,!؟?۔-_") for t in re.split(r"[\s-]+", ascii_text) if t.strip(".,!؟?۔-_")]
    if not raw_tokens:
        return None
    collected: list[str] = []
    matched_digit_tokens: list[str] = []
    non_digit_tokens = 0
    for tok in raw_tokens:
        if tok.isdigit():
            collected.append(tok)
            matched_digit_tokens.append(tok)
        elif tok in SPOKEN_DIGIT_WORDS:
            collected.append(SPOKEN_DIGIT_WORDS[tok])
            matched_digit_tokens.append(tok)
        elif tok in DIGIT_FILLER_WORDS:
            continue
        else:
            non_digit_tokens += 1
    digits = "".join(collected)
    if not digits:
        return None
    if len(digits) == CNIC_DIGIT_LENGTH:
        return digits
    if len(digits) == 1 and all(tok in AMBIGUOUS_SINGLE_DIGIT_HOMOPHONES for tok in matched_digit_tokens):
        return None
    # Accept partial spoken digits (min_digits..13) when the utterance is purely digits & digit filler words
    if min_digits <= len(digits) <= CNIC_DIGIT_LENGTH and non_digit_tokens == 0:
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


ACCESSIBILITY_PHRASE_RULES: tuple[tuple[tuple[str, ...], str, float, str, str], ...] = (
    (
        ("speaker mode", "echo safe", "headphone mode", "barge in", "اسپیکر موڈ", "ہیڈ فون موڈ"),
        "TOGGLE_BARGE_IN",
        0.95,
        "Toggling headphone barge-in mode.",
        "ہیڈ فون اور اسپیکر موڈ تبدیل کیا جا رہا ہے۔",
    ),
    (
        ("sign out", "log out", "logout", "exit booth", "باہر نکلیں", "لاگ آؤٹ"),
        "SIGN_OUT",
        0.96,
        "Signing out safely.",
        "محفوظ طریقے سے لاگ آؤٹ کیا جا رہا ہے۔",
    ),
    (
        ("mute", "unmute", "silent", "خاموش", "آواز بند", "آواز کھولیں"),
        "TOGGLE_MUTE",
        0.95,
        "Toggling voice mute.",
        "آواز بند یا چالو کی جا رہی ہے۔",
    ),
    (
        ("faster", "speed up", "tez", "تیز بولیں", "رفتار بڑھائیں"),
        "SPEED_UP",
        0.94,
        "Increasing speech speed.",
        "آواز کی رفتار بڑھائی جا رہی ہے۔",
    ),
    (
        ("slower", "slow down", "ahista", "آہستہ بولیں", "رفتار کم"),
        "SPEED_DOWN",
        0.94,
        "Decreasing speech speed.",
        "آواز کی رفتار کم کی جا رہی ہے۔",
    ),
    (
        ("louder", "volume up", "آواز بڑھائیں", "اونچا"),
        "VOLUME_UP",
        0.94,
        "Increasing volume.",
        "آواز اونچی کی جا رہی ہے۔",
    ),
    (
        ("quieter", "volume down", "آواز کم", "دھیما"),
        "VOLUME_DOWN",
        0.94,
        "Decreasing volume.",
        "آواز کم کی جا رہی ہے۔",
    ),
    (
        ("high contrast", "low contrast", "normal contrast", "contrast", "change theme", "dark mode", "light mode", "زیادہ کنٹراسٹ", "کم کنٹراسٹ", "تھیم"),  # noqa: E501
        "TOGGLE_CONTRAST",
        0.94,
        "Toggling high contrast mode.",
        "ہائی کنٹراسٹ موڈ تبدیل کیا جا رہا ہے۔",
    ),
    (
        ("brightness", "dim screen", "brighter", "darker", "too bright", "روشنی"),
        "TOGGLE_BRIGHTNESS",
        0.94,
        "Toggling screen brightness.",
        "اسکرین کی روشنی تبدیل کی جا رہی ہے۔",
    ),
    (
        ("zoom in", "bigger text", "larger text", "increase text", "متن بڑا"),
        "ZOOM_IN",
        0.94,
        "Increasing text size.",
        "متن کا سائز بڑھایا جا رہا ہے۔",
    ),
    (
        ("zoom out", "smaller text", "decrease text", "متن چھوٹا"),
        "ZOOM_OUT",
        0.94,
        "Decreasing text size.",
        "متن کا سائز کم کیا جا رہا ہے۔",
    ),
    (
        ("close help", "close assistant", "مدد بند", "بند کریں"),
        "CLOSE_CHATBOT",
        0.94,
        "Closing the help assistant.",
        "ووٹنگ مددگار بند کیا جا رہا ہے۔",
    ),
)


def _match_accessibility_intent(
    *,
    tokens: list[str],
    lower: str,
    screen: str,
    language: str,
) -> dict[str, Any] | None:
    """Match blind-voter accessibility & editing controls deterministically in <1ms (EVOT-88)."""
    if (
        any(w in tokens for w in ("backspace", "erase"))
        or any(p in lower for p in ("delete last", "remove last", "aik hinsa", "ایک ہندسہ"))
        or ("delete" in tokens and screen == "PRE_VOTING_LOGIN")
    ):
        res = _constrain_action(screen, "DELETE_LAST_DIGIT", {}, 0.95, language)
        res["spoken_feedback_en"] = "Deleted the last digit."
        res["spoken_feedback_ur"] = "آخری ہندسہ مٹا دیا گیا۔"
        return res

    for phrases, action, conf, en_fb, ur_fb in ACCESSIBILITY_PHRASE_RULES:
        if any(p in lower for p in phrases):
            res = _constrain_action(screen, action, {}, conf, language)
            res["spoken_feedback_en"] = en_fb
            res["spoken_feedback_ur"] = ur_fb
            return res

    return None


PREV_OPTION_PHRASES = ("previous candidate", "previous option", "پچھلا امیدوار", "پچھلے امیدوار")
PREV_OPTION_TOKENS = ("previous", "prev", "پچھلا", "پچھلے", "پیچھے", "peeche", "pichla", "اوپر")
BACK_PHRASES = ("go back", "واپس جائیں")
BACK_TOKENS = ("back", "return", "wapis", "واپس")


def _extract_ballot_option_number(lower: str, tokens: list[str], option_count: int) -> int | None:
    """Extract a 1..option_count (max 25) ballot option from EN/UR words, ordinals, or digits."""
    upper_bound = min(option_count, MAX_BALLOT_OPTIONS)
    if upper_bound < 1:
        return None

    # 1. Multi-word compound English numbers first (e.g. "twenty five" before "twenty")
    for idx in range(len(tokens) - 1):
        bigram = f"{tokens[idx]} {tokens[idx + 1]}"
        compound_num = OPTION_COMPOUND_WORD_MAP.get(bigram)
        if compound_num is not None:
            return compound_num if 1 <= compound_num <= upper_bound else None

    # 2. Standalone ASCII or Urdu numerals (e.g. "option 10", "#12", "21st")
    ascii_lower = lower.translate(URDU_DIGIT_TRANSLATION)
    for match in re.finditer(r"(?<!\d)(\d+)(?:st|nd|rd|th)?(?!\d)", ascii_lower):
        val = int(match.group(1))
        if 1 <= val <= upper_bound:
            return val

    # 3. Single-token English, Roman Urdu, and Urdu option words/ordinals (1..25)
    for tok in tokens:
        opt_num = OPTION_WORD_MAP.get(tok)
        if opt_num is not None and 1 <= opt_num <= upper_bound:
            return opt_num
    return None


def _constrained_feedback(
    *,
    screen: str,
    action: str,
    confidence: float,
    language: str,
    en_fb: str,
    ur_fb: str,
) -> dict[str, Any]:
    res = _constrain_action(screen, action, {}, confidence, language)
    if res["action"] != "CLARIFY":
        res["spoken_feedback_en"] = en_fb
        res["spoken_feedback_ur"] = ur_fb
    return res


def _match_navigation_intent(
    *,
    tokens: list[str],
    lower: str,
    screen: str,
    language: str,
) -> dict[str, Any] | None:
    policies = load_screen_policies()
    allowed = set((policies.get(screen) or policies["PRE_VOTING_LOGIN"])["allowed_actions"])

    if any(p in lower for p in PREV_OPTION_PHRASES) or any(w in tokens for w in PREV_OPTION_TOKENS):
        if "PREV_OPTION" in allowed:
            return _constrained_feedback(
                screen=screen,
                action="PREV_OPTION",
                confidence=0.94,
                language=language,
                en_fb="Moving to the previous option.",
                ur_fb="پچھلے اختیار پر جایا جا رہا ہے۔",
            )
        return _constrained_feedback(
            screen=screen,
            action="BACK",
            confidence=0.94,
            language=language,
            en_fb="Going back.",
            ur_fb="واپس جایا جا رہا ہے۔",
        )

    if any(p in lower for p in BACK_PHRASES) or any(w in tokens for w in BACK_TOKENS):
        return _constrained_feedback(
            screen=screen,
            action="BACK",
            confidence=0.94,
            language=language,
            en_fb="Going back.",
            ur_fb="واپس جایا جا رہا ہے۔",
        )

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
        (
            ("next", "scroll", "agla", "aage", "آگے", "اگلا", "اگلے", "نیچے"),
            "NEXT_OPTION",
            0.93,
            "Moving to the next option.",
            "اگلے اختیار پر جایا جا رہا ہے۔",
        ),
    ]
    for keywords, action, conf, en_fb, ur_fb in nav_rules:
        if any(w in tokens for w in keywords):
            return _constrained_feedback(
                screen=screen,
                action=action,
                confidence=conf,
                language=language,
                en_fb=en_fb,
                ur_fb=ur_fb,
            )

    confirm_words = ("yes", "confirm", "approve", "ok", "haan", "ji", "ہاں", "منظور", "تصدیق")
    if any(w in tokens for w in confirm_words) or "جی ہاں" in lower:
        return _constrained_feedback(
            screen=screen,
            action="CONFIRM",
            confidence=0.95,
            language=language,
            en_fb="Confirmed.",
            ur_fb="تصدیق کر دی گئی ہے۔",
        )
    return None


def _match_cnic_intent(
    *,
    raw: str,
    screen: str,
    language: str,
    min_digits: int = MIN_PARTIAL_CNIC_DIGITS,
) -> dict[str, Any] | None:
    if screen != "PRE_VOTING_LOGIN":
        return None
    cnic = _extract_cnic_digits(raw, min_digits=min_digits)
    if not cnic:
        return None
    res = _constrain_action(screen, "ENTER_CNIC", {"cnic": cnic, "digits": cnic}, 0.98, language)
    if len(cnic) == CNIC_DIGIT_LENGTH:
        res["spoken_feedback_en"] = "13-digit CNIC captured. Press Enter or say confirm to continue."
        res["spoken_feedback_ur"] = (
            "تیرہ ہندسوں کا شناختی کارڈ نمبر درج ہو گیا۔ تصدیق کے لیے انٹر دبائیں یا ہاں بولیں۔"
        )
    else:
        res["spoken_feedback_en"] = f"Added {len(cnic)} digit{'s' if len(cnic) > 1 else ''}."
        res["spoken_feedback_ur"] = (
            "1 ہندسہ درج کر دیا گیا۔" if len(cnic) == 1 else f"{len(cnic)} ہندسے درج کر دیے گئے۔"
        )
    return res


def interpret_voter_utterance(
    *,
    utterance: str,
    screen: str,
    language: str = "ur",
    option_count: int = 9,
    min_cnic_digits: int = LEGACY_MIN_PARTIAL_CNIC_DIGITS,
) -> dict[str, Any]:
    """Tier-1 <5ms Bilingual EN+UR Deterministic Fast-Path + Constrained Policy Gate (ADR-021 / EVOT-88)."""
    raw = utterance.strip()
    lower = raw.lower()
    tokens = [t.strip(".,!؟?۔'\"#") for t in re.split(r"\s+", lower) if t.strip(".,!؟?۔'\"#")]

    if any(w in tokens for w in ("chatbot", "madad", "help", "مدد", "چیٹ")) or lower.startswith("hey "):
        res = _constrain_action(screen, "OPEN_CHATBOT", {}, 0.96, language)
        res["spoken_feedback_en"] = "Opening the voting help assistant. Ask your question."
        res["spoken_feedback_ur"] = "ووٹنگ مددگار کھولا جا رہا ہے۔ براہ کرم اپنا سوال پوچھیں۔"
        return res

    if any(w in tokens for w in ("english", "انگریزی", "انگلش")):
        res = _constrain_action(screen, "SWITCH_LANGUAGE", {"target_language": "en"}, 0.97, "en")
        res["spoken_feedback_en"] = "Language switched to English."
        res["spoken_feedback_ur"] = "زبان انگریزی منتخب کر لی گئی ہے۔"
        return res
    if any(w in tokens for w in ("urdu", "اردو")):
        res = _constrain_action(screen, "SWITCH_LANGUAGE", {"target_language": "ur"}, 0.97, "ur")
        res["spoken_feedback_en"] = "Language switched to Urdu."
        res["spoken_feedback_ur"] = "زبان اردو منتخب کر لی گئی ہے۔"
        return res

    a11y_match = _match_accessibility_intent(tokens=tokens, lower=lower, screen=screen, language=language)
    if a11y_match is not None:
        return a11y_match

    cnic_match = _match_cnic_intent(raw=raw, screen=screen, language=language, min_digits=min_cnic_digits)
    if cnic_match is not None:
        return cnic_match

    nav_match = _match_navigation_intent(tokens=tokens, lower=lower, screen=screen, language=language)
    if nav_match is not None:
        return nav_match

    if screen in {"NA_BALLOT", "PA_BALLOT"}:
        opt_num = _extract_ballot_option_number(lower, tokens, option_count)
        if opt_num is not None:
            res = _constrain_action(screen, "SELECT_OPTION", {"option_number": opt_num}, 0.96, language)
            res["spoken_feedback_en"] = f"Selected option {opt_num}. Listen to read-back and confirm."
            res["spoken_feedback_ur"] = f"آپشن {opt_num} منتخب کیا گیا ہے۔ براہ کرم دوبارہ سن کر تصدیق کریں۔"
            return res

    return _constrain_action(screen, "CLARIFY", {}, 0.35, language)


def _build_llm_system_prompt(rules: dict[str, Any], *, screen: str, language: str) -> str:
    primary_lang = "natural Pakistani Urdu (اردو)" if language == "ur" else "clear, concise English"
    screen_hint = (rules.get("screen_guidance", {}).get(screen) or {}).get("en", "")
    manual = load_assistant_manual()
    return (
        "You are the official Neutral Voting Help Assistant for the Pakistan Accessible E-Voting System "
        "for visually impaired voters.\n"
        f"System Context: {rules.get('system_context_summary', '')}\n"
        f"Voter's Current Screen ({screen}): {screen_hint}\n"
        f"Primary Spoken Language: {primary_lang}\n"
        f"Official System Manual:\n{manual}\n\n"
        "Respond ONLY with a valid JSON object matching this exact schema:\n"
        "{\n"
        '  "reply_en": "<2-4 warm, clear, plain spoken English sentences>",\n'
        '  "reply_ur": "<2-4 warm, natural Pakistani Urdu sentences>"\n'
        "}\n"
        "Strict Rules:\n"
        "1. Be warm, conversational, clear, and concise (2-4 short sentences ideal for headphone TTS).\n"
        "2. Always provide BOTH non-empty reply_en (clear English) and reply_ur (clean Pakistani Urdu script).\n"
        "3. NEVER open with 'Wa-Alaikum-Assalam' or 'وعلیکم السلام' unless the user actually greeted with Salaam "
        "(Assalam-o-Alaikum / Salam / السلام علیکم). Answer ordinary questions and non-Salaam greetings directly.\n"
        "4. Stay strictly within the context of this E-Voting System, its accessibility features, "
        "procedures, security/privacy, and troubleshooting. Politely redirect unrelated topics back to voting.\n"
        "5. NEVER recommend, endorse, criticize, or discuss the merits of any political candidate or party.\n"
        "6. Never ask the voter who they voted for or plan to vote for.\n"
        "7. Output plain spoken text inside reply_en/reply_ur only (no markdown bullets, no asterisks, no internal codes)."  # noqa: E501
    )


def _post_json_request(
    *,
    url: str,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_LLM_FALLBACK_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    if not url.startswith(("http://", "https://")):
        return None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            parsed = json.loads(resp.read().decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        host = urllib.parse.urlsplit(url).hostname or "unknown"
        status_code = exc.code if isinstance(exc, urllib.error.HTTPError) else "n/a"
        logger.warning(
            "AI provider request failed [host=%s, status=%s, err=%s]",
            host,
            status_code,
            type(exc).__name__,
        )
        return None


def _build_gemini_endpoint(api_key: str, model: str) -> tuple[str, dict[str, str], str]:
    """Build Gemini REST endpoint with x-goog-api-key header (supports Gemini 3.5 / 2.5 keys & Vertex override)."""
    cleaned_key = api_key.strip()
    vertex_override = (os.environ.get("GEMINI_USE_VERTEX_EXPRESS", "") or "").strip().lower() in {"1", "true", "yes"}
    if vertex_override:
        url = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent"
        return url, {"x-goog-api-key": cleaned_key}, "systemInstruction"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    return url, {"x-goog-api-key": cleaned_key}, "system_instruction"


CANONICAL_ACTION_URDU_FEEDBACK: dict[str, tuple[str, str]] = {
    "ENTER_CNIC": ("CNIC digits captured.", "شناختی کارڈ کے ہندسے درج کر دیے گئے۔"),
    "DELETE_LAST_DIGIT": ("Deleted the last digit.", "آخری ہندسہ مٹا دیا گیا۔"),
    "CANCEL_CLEAR": ("Cleared.", "صاف کر دیا گیا۔"),
    "BACK": ("Going back.", "واپس جایا جا رہا ہے۔"),
    "CONFIRM": ("Confirmed.", "تصدیق کر دی گئی ہے۔"),
    "REPEAT": ("Repeating instructions.", "ہدایات دوبارہ سنائی جا رہی ہیں۔"),
    "NEXT_OPTION": ("Moving to the next option.", "اگلے اختیار پر جایا جا رہا ہے۔"),
    "PREV_OPTION": ("Moving to the previous option.", "پچھلے اختیار پر جایا جا رہا ہے۔"),
    "SWITCH_LANGUAGE": ("Switching language.", "زبان تبدیل کی جا رہی ہے۔"),
    "TOGGLE_MUTE": ("Toggling mute.", "آواز بند یا چالو کی جا رہی ہے۔"),
    "SPEED_UP": ("Increasing speech speed.", "آواز کی رفتار بڑھائی جا رہی ہے۔"),
    "SPEED_DOWN": ("Decreasing speech speed.", "آواز کی رفتار کم کی جا رہی ہے۔"),
    "VOLUME_UP": ("Increasing volume.", "آواز اونچی کی جا رہی ہے۔"),
    "VOLUME_DOWN": ("Decreasing volume.", "آواز کم کی جا رہی ہے۔"),
    "TOGGLE_CONTRAST": ("Toggling high contrast mode.", "ہائی کنٹراسٹ موڈ تبدیل کیا جا رہا ہے۔"),
    "TOGGLE_BRIGHTNESS": ("Toggling screen brightness.", "اسکرین کی روشنی تبدیل کی جا رہی ہے۔"),
    "ZOOM_IN": ("Increasing text size.", "متن کا سائز بڑھایا جا رہا ہے۔"),
    "ZOOM_OUT": ("Decreasing text size.", "متن کا سائز کم کیا جا رہا ہے۔"),
    "TOGGLE_BARGE_IN": ("Switching headphone and speaker mode.", "ہیڈ فون اور اسپیکر موڈ تبدیل کیا جا رہا ہے۔"),
    "OPEN_CHATBOT": ("Opening the voting help assistant.", "ووٹنگ مددگار کھولا جا رہا ہے۔"),
    "CLOSE_CHATBOT": ("Closing the voting help assistant.", "ووٹنگ مددگار بند کیا جا رہا ہے۔"),
    "SIGN_OUT": ("Signing out safely.", "محفوظ طریقے سے لاگ آؤٹ کیا جا رہا ہے۔"),
}


def _is_clean_urdu_text(text: str) -> bool:
    """Reject non-Urdu script hallucinations (e.g. Bengali/Devanagari/CJK from tiny local models)."""
    if not text:
        return False
    has_arabic_urdu = any("\u0600" <= ch <= "\u06ff" for ch in text)
    has_foreign_script = any(
        ("\u0900" <= ch <= "\u09ff") or ("\u4e00" <= ch <= "\u9fff") or ("\u0400" <= ch <= "\u04ff")
        for ch in text
    )
    return has_arabic_urdu and not has_foreign_script


def _gemini_thinking_config(model: str) -> dict[str, Any] | None:
    if model.startswith("gemini-2.5"):
        return {"thinkingBudget": 0}
    if model.startswith("gemini-3"):
        return {"thinkingLevel": "MINIMAL"}
    return None


def _call_provider_text(
    *,
    provider: str,
    system_prompt: str,
    user_text: str,
    recent_turns: list[dict[str, str]],
    json_mode: bool = False,
    timeout: float = DEFAULT_LLM_FALLBACK_TIMEOUT_SECONDS,
) -> str | None:
    if provider == "ollama":
        base_url = (
            getattr(settings, "OLLAMA_BASE_URL", None)
            or os.environ.get("OLLAMA_BASE_URL", "http://host.docker.internal:11434")
        ).rstrip("/")
        model = getattr(settings, "OLLAMA_MODEL", None) or os.environ.get("OLLAMA_MODEL", "qwen2.5:1.5b")
        messages = [{"role": "system", "content": system_prompt}]
        messages.extend({"role": t["role"], "content": t["text"]} for t in recent_turns)
        messages.append({"role": "user", "content": user_text})
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
            "options": {"temperature": 0.1 if json_mode else 0.3, "num_predict": 320, "num_ctx": 4096},
        }
        if json_mode:
            body["format"] = "json"
        data = _post_json_request(url=f"{base_url}/api/chat", body=body, timeout=timeout)
        return ((data or {}).get("message") or {}).get("content", "").strip() or None

    if provider == "gemini":
        api_key = getattr(settings, "GEMINI_API_KEY", None) or os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            return None
        model = getattr(settings, "GEMINI_MODEL", None) or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        contents = [
            {"role": "model" if t["role"] == "assistant" else "user", "parts": [{"text": t["text"]}]}
            for t in recent_turns
        ]
        contents.append({"role": "user", "parts": [{"text": user_text}]})
        gen_cfg: dict[str, Any] = {"temperature": 0.15 if json_mode else 0.3, "maxOutputTokens": 512}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        thinking_cfg = _gemini_thinking_config(model)
        if thinking_cfg is not None:
            gen_cfg["thinkingConfig"] = thinking_cfg
        url, headers, sys_key = _build_gemini_endpoint(api_key, model)
        body = {
            sys_key: {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": gen_cfg,
        }
        data = _post_json_request(url=url, body=body, headers=headers, timeout=timeout)
        parts = (((data or {}).get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts).strip() or None

    if provider == "openai":
        api_key = getattr(settings, "OPENAI_API_KEY", None) or os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            return None
        model = getattr(settings, "OPENAI_MODEL", None) or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        messages = [{"role": "system", "content": system_prompt}]
        messages.extend({"role": t["role"], "content": t["text"]} for t in recent_turns)
        messages.append({"role": "user", "content": user_text})
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0.15 if json_mode else 0.25,
            "max_tokens": 512,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        data = _post_json_request(
            url="https://api.openai.com/v1/chat/completions",
            body=body,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )
        choices = (data or {}).get("choices") or []
        return (((choices[0].get("message") or {}).get("content")) if choices else "").strip() or None

    return None


def _get_llm_timeouts() -> tuple[float, float]:
    primary_t = float(
        getattr(settings, "AI_LLM_PRIMARY_TIMEOUT_SECONDS", DEFAULT_LLM_PRIMARY_TIMEOUT_SECONDS)
        or DEFAULT_LLM_PRIMARY_TIMEOUT_SECONDS
    )
    fallback_t = float(
        getattr(settings, "AI_LLM_FALLBACK_TIMEOUT_SECONDS", DEFAULT_LLM_FALLBACK_TIMEOUT_SECONDS)
        or DEFAULT_LLM_FALLBACK_TIMEOUT_SECONDS
    )
    return primary_t, fallback_t


def _try_llm_assistant_reply(
    *,
    provider: str,
    question: str,
    language: str,
    screen: str,
    history: list[dict[str, str]],
    rules: dict[str, Any],
) -> tuple[str | None, str]:
    """Attempt Tier-3 bilingual structured-JSON reply with primary -> automatic failover cascade."""
    system_prompt = _build_llm_system_prompt(rules, screen=screen, language=language)
    primary_timeout, fallback_timeout = _get_llm_timeouts()
    reply = _call_provider_text(
        provider=provider,
        system_prompt=system_prompt,
        user_text=question,
        recent_turns=history[-6:],
        json_mode=True,
        timeout=primary_timeout,
    )
    if reply:
        return reply, provider

    fallback = get_fallback_llm_provider()
    if fallback != "none":
        fb_reply = _call_provider_text(
            provider=fallback,
            system_prompt=system_prompt,
            user_text=question,
            recent_turns=history[-6:],
            json_mode=True,
            timeout=fallback_timeout,
        )
        if fb_reply:
            return fb_reply, f"{fallback}_fallback"
    return None, provider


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


def _resolve_bilingual_assistant_llm_reply(
    *,
    raw_reply: str,
    language: str,
    lower: str,
    tokens: set[str],
    rules: dict[str, Any],
    screen_cfg: dict[str, str],
) -> tuple[str, str]:
    """Ensure legacy /ai/assistant/ always returns BOTH non-empty reply_en and clean Urdu reply_ur."""
    parsed = _parse_json_object(raw_reply)
    if parsed is not None:
        en_text = str(parsed.get("reply_en") or "").strip()
        ur_text = str(parsed.get("reply_ur") or "").strip()
    else:
        cleaned_raw = raw_reply.strip()
        is_urdu_raw = _is_clean_urdu_text(cleaned_raw)
        en_text = cleaned_raw if (language == "en" or not is_urdu_raw) else ""
        ur_text = cleaned_raw if is_urdu_raw else ""

    if any(re.search(pattern, lower) for pattern in CURRENT_SCREEN_PATTERNS):
        fallback_en, fallback_ur = screen_cfg["en"], screen_cfg["ur"]
    else:
        best_topic = _find_best_topic(lower, tokens, rules["topics"])
        if best_topic is not None:
            fallback_en, fallback_ur = best_topic["en"], best_topic["ur"]
        else:
            fallback_en, fallback_ur = screen_cfg["en"], screen_cfg["ur"]

    final_en = en_text or fallback_en
    final_ur = ur_text if _is_clean_urdu_text(ur_text) else fallback_ur
    return final_en, final_ur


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
    screen_cfg = rules.get("screen_guidance", {}).get(screen) or rules["screen_guidance"]["PRE_VOTING_LOGIN"]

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

    # 2. Tier-3 LLM provider cascade (gemini / openai / ollama + automatic failover)
    if provider in {"ollama", "gemini", "openai"}:
        llm_reply, served_by = _try_llm_assistant_reply(
            provider=provider,
            question=cleaned,
            language=language,
            screen=screen,
            history=turns,
            rules=rules,
        )
        if llm_reply:
            reply_en, reply_ur = _resolve_bilingual_assistant_llm_reply(
                raw_reply=llm_reply,
                language=language,
                lower=lower,
                tokens=tokens,
                rules=rules,
                screen_cfg=screen_cfg,
            )
            return _build_bilingual_reply(
                en=reply_en,
                ur=reply_ur,
                language=language,
                topic_id="conversational_llm",
                provider=served_by,
            )

    # 3. Screen-aware contextual guidance ("where am I?", "what do I do next?")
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


def _build_structured_router_prompt(
    *,
    rules: dict[str, Any],
    screen: str,
    allowed_actions: list[str],
    option_count: int,
    screen_state: dict[str, Any],
    source: str = "voice_command",
) -> str:
    screen_hint = (rules.get("screen_guidance", {}).get(screen) or {}).get("en", "")
    manual = load_assistant_manual()
    source_guidance = (
        "Interaction Context: The voter is chatting with you inside the OPEN Help Assistant drawer. "
        "Respond warmly and naturally to greetings, casual chitchat ('hello', 'hey', 'how are you', "
        "'Assalam-o-Alaikum', 'who are you', 'thanks'), and multi-turn follow-up questions using prior "
        "conversation turns and Safe Screen State. Always set mode='ANSWER' and action=null for greetings, "
        "chitchat, acknowledgments ('ok', 'thanks', 'got it'), and questions. ONLY set mode='ACTION' when "
        "the voter explicitly asks to trigger a booth control (e.g. 'delete my last digit', 'switch to English', "
        "'turn up volume', 'select candidate 2', 'close help'). NEVER return mode='CLARIFY' for greetings or chitchat."
        if source == "chat_drawer"
        else "Interaction Context: Live hands-free booth microphone command."
    )
    return (
        "You are the Grounded Voice & Chat Assistant for the Pakistan Accessible E-Voting System "
        "for visually impaired voters.\n"
        f"{source_guidance}\n"
        f"Active Screen: {screen} ({screen_hint})\n"
        f"Allowed Actions on this Screen: {json.dumps(allowed_actions)}\n"
        f"Option Count: {option_count}\n"
        f"Safe Screen State: {json.dumps(screen_state)}\n"
        f"Official System Manual:\n{manual}\n\n"
        "Respond ONLY with a valid JSON object matching this exact schema:\n"
        "{\n"
        '  "mode": "ACTION" | "ANSWER" | "CLARIFY",\n'
        '  "action": "<one of Allowed Actions or null>",\n'
        '  "payload": {},\n'
        '  "reply_en": "<1-3 warm, natural plain spoken English sentences>",\n'
        '  "reply_ur": "<1-3 warm, natural Pakistani Urdu sentences>",\n'
        '  "confidence": 0.9\n'
        "}\n"
        "Strict Rules:\n"
        "1. If the voter explicitly wants to perform an operation on this screen (e.g. 'take off the last "
        "number' -> DELETE_LAST_DIGIT, 'pick the second one' -> SELECT_OPTION with payload {\"option_number\": 2}), "
        "set mode='ACTION' and pick the exact action from Allowed Actions.\n"
        "2. For greetings, friendly chitchat, questions, or follow-ups, set mode='ANSWER', action=null, and directly "
        "answer what the voter actually said while using Safe Screen State and conversation history.\n"
        "3. NEVER recommend, endorse, criticize, or discuss any political candidate or party.\n"
        "4. Plain spoken text only in reply_en/reply_ur (no markdown, no bullets, no internal codes).\n"
        "5. NEVER open with 'Wa-Alaikum-Assalam' or 'وعلیکم السلام' unless the voter explicitly greeted with Salaam "
        "(Assalam-o-Alaikum / Salam / السلام علیکم). Answer ordinary questions and non-Salaam greetings directly."
    )


def _parse_json_object(raw_text: str | None) -> dict[str, Any] | None:
    if not raw_text:
        return None
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _call_structured_llm(
    *,
    provider: str,
    system_prompt: str,
    utterance: str,
    history: list[dict[str, str]],
    timeout: float = DEFAULT_LLM_PRIMARY_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """Invoke a single configured Layer-3 LLM in strict JSON mode (Gemini / OpenAI / Ollama)."""
    raw_json_text = _call_provider_text(
        provider=provider,
        system_prompt=system_prompt,
        user_text=utterance,
        recent_turns=history[-8:],
        json_mode=True,
        timeout=timeout,
    )
    return _parse_json_object(raw_json_text)


def _build_compact_ollama_prompt(
    *,
    screen: str,
    allowed_actions: list[str],
    option_count: int,
    screen_state: dict[str, Any],
    source: str = "voice_command",
) -> str:
    """Compact high-signal prompt for fast (<4s) local Ollama failover on 2 GB VRAM laptops."""
    return (
        "You are the friendly, neutral Voice & Chat Assistant for the Pakistan Accessible E-Voting Booth.\n"
        f"Source: {source} | Screen: {screen} | Option Count: {option_count} | State: {json.dumps(screen_state)}\n"
        f"Allowed Actions: {json.dumps(allowed_actions)}\n"
        "Facts: 13-digit CNIC + fingerprint login; NA then PA ballots with randomized numbers (1..25); "
        "next/previous browse candidates while back returns to previous step; "
        "speech speeds 0.5x/0.75x/1x/1.12x/1.5x/2x; "
        "10-min session timer with 2-min & 30-sec warnings; RSA blind-signature secret ballot; 10-sec auto-logout.\n"
        "For greetings, chitchat, or questions, reply warmly with mode='ANSWER' and action=null. "
        "Only say Wa-Alaikum-Assalam if the voter greeted with Salaam. "
        "Only use mode='ACTION' when explicitly asked to run an Allowed Action.\n"
        'Reply ONLY JSON: {"mode":"ACTION"|"ANSWER"|"CLARIFY","action":<Allowed Action or null>,'
        '"payload":{},"reply_en":"short warm English","reply_ur":"short warm Urdu","confidence":0.9}.\n'
        "Never endorse any candidate or party."
    )


def _call_structured_llm_cascade(
    *,
    primary_provider: str,
    system_prompt: str,
    compact_prompt: str,
    utterance: str,
    history: list[dict[str, str]],
) -> tuple[dict[str, Any] | None, str]:
    """Try primary cloud LLM -> automatic local failover LLM -> (None, 'none')."""
    primary_timeout, fallback_timeout = _get_llm_timeouts()
    if primary_provider != "none":
        prompt = compact_prompt if primary_provider == "ollama" else system_prompt
        parsed = _call_structured_llm(
            provider=primary_provider,
            system_prompt=prompt,
            utterance=utterance,
            history=history,
            timeout=primary_timeout,
        )
        if parsed is not None:
            return parsed, f"layer3_llm_{primary_provider}"

    fallback_provider = get_fallback_llm_provider()
    if fallback_provider != "none":
        fb_prompt = compact_prompt if fallback_provider == "ollama" else system_prompt
        fb_parsed = _call_structured_llm(
            provider=fallback_provider,
            system_prompt=fb_prompt,
            utterance=utterance,
            history=history,
            timeout=fallback_timeout,
        )
        if fb_parsed is not None:
            return fb_parsed, f"layer3_llm_{fallback_provider}_fallback"

    return None, "none"


def _build_route_envelope(
    *,
    mode: str,
    action: str | None,
    payload: dict[str, Any],
    en: str,
    ur: str,
    confidence: float,
    layer: str,
    language: str,
    topic_id: str = "",
    refused_partisan: bool = False,
) -> dict[str, Any]:
    return {
        "mode": mode,
        "action": action,
        "payload": payload,
        "reply_en": en,
        "reply_ur": ur,
        "reply": (ur or en) if language == "ur" else (en or ur),
        "confidence": round(confidence, 2),
        "layer": layer,
        "topic_id": topic_id,
        "refused_partisan": refused_partisan,
        "grounded": True,
        "language": language,
    }


def _normalize_enter_cnic_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize Layer-3 LLM ENTER_CNIC payloads (e.g. {'digit': '5'}) into {'digits': '5', 'cnic': '5'}."""
    raw_val: Any = None
    for key in ("digits", "cnic", "digit", "number", "value"):
        if payload.get(key) is not None:
            raw_val = payload.get(key)
            break
    if raw_val is None:
        return None
    raw_str = str(raw_val).translate(URDU_DIGIT_TRANSLATION)
    digits = "".join(ch for ch in raw_str if ch.isdigit())
    if not digits:
        digits = _extract_cnic_digits(raw_str, min_digits=1) or ""
    if not (1 <= len(digits) <= CNIC_DIGIT_LENGTH):
        return None
    return {"digits": digits, "cnic": digits}


def _evaluate_llm_structured_result(
    *,
    parsed: dict[str, Any],
    screen: str,
    language: str,
    option_count: int,
    layer: str,
    source: str = "voice_command",
) -> dict[str, Any] | None:
    raw_mode = str(parsed.get("mode", "ANSWER")).upper()
    raw_action = parsed.get("action")
    raw_payload = parsed.get("payload") if isinstance(parsed.get("payload"), dict) else {}
    reply_en = str(parsed.get("reply_en") or "").strip()
    reply_ur = str(parsed.get("reply_ur") or "").strip()
    conf = float(parsed.get("confidence") or 0.8)

    # Inside the already-open chat drawer, never re-trigger OPEN_CHATBOT as an action.
    if source == "chat_drawer" and raw_action == "OPEN_CHATBOT":
        raw_mode = "ANSWER"
        raw_action = None

    if raw_mode == "ACTION" and isinstance(raw_action, str):
        checked = _constrain_action(screen, raw_action, raw_payload, conf, language)
        if checked["action"] == "SELECT_OPTION":
            opt = checked["payload"].get("option_number")
            if not isinstance(opt, int) or not (1 <= opt <= option_count):
                checked["action"] = "CLARIFY"
        elif checked["action"] == "ENTER_CNIC":
            normalized = _normalize_enter_cnic_payload(checked["payload"])
            if normalized is None:
                checked["action"] = "CLARIFY"
            else:
                checked["payload"] = normalized
        if checked["action"] != "CLARIFY":
            canon_en, canon_ur = CANONICAL_ACTION_URDU_FEEDBACK.get(
                checked["action"],
                ("Executing your command.", "آپ کی ہدایت پر عمل کیا جا رہا ہے۔"),
            )
            safe_en = reply_en or checked.get("spoken_feedback_en") or canon_en
            safe_ur = reply_ur if _is_clean_urdu_text(reply_ur) else (checked.get("spoken_feedback_ur") or canon_ur)
            return _build_route_envelope(
                mode="ACTION",
                action=checked["action"],
                payload=checked["payload"],
                en=safe_en,
                ur=safe_ur,
                confidence=checked["confidence"],
                layer=layer,
                language=checked.get("language", language),
                topic_id=f"llm_action_{checked['action'].lower()}",
            )
        return _build_route_envelope(
            mode="CLARIFY",
            action="CLARIFY",
            payload={},
            en=checked.get("spoken_feedback_en", "That command is not available on this screen."),
            ur=checked.get("spoken_feedback_ur", "یہ کمانڈ اس اسکرین پر دستیاب نہیں ہے۔"),
            confidence=0.4,
            layer=layer,
            language=language,
            topic_id="policy_firewall_clarify",
        )

    if reply_en or reply_ur:
        safe_ur = (
            reply_ur
            if _is_clean_urdu_text(reply_ur)
            else "میں آپ کا ووٹنگ مددگار ہوں۔ آپ ووٹنگ، شناختی کارڈ، یا کسی بھی کنٹرول کے بارے میں پوچھ سکتے ہیں۔"
        )
        return _build_route_envelope(
            mode="ANSWER" if raw_mode == "ANSWER" or source == "chat_drawer" else "CLARIFY",
            action=None if raw_mode == "ANSWER" or source == "chat_drawer" else "CLARIFY",
            payload={},
            en=reply_en or reply_ur,
            ur=safe_ur,
            confidence=conf,
            layer=layer,
            language=language,
            topic_id="llm_grounded_answer",
        )
    return None


def _best_scored_topic(
    lower: str,
    tokens: set[str],
    topics: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float]:
    best_topic = None
    best_score = 0.0
    for topic in topics:
        score = _score_topic_match(lower, tokens, topic["keywords"])
        if score > best_score:
            best_score = score
            best_topic = topic
    return best_topic, best_score


def _try_layer3_route(
    *,
    llm_provider: str,
    rules: dict[str, Any],
    screen: str,
    allowed_actions: list[str],
    option_count: int,
    screen_state: dict[str, Any],
    source: str,
    cleaned: str,
    history: list[dict[str, str]],
    language: str,
) -> dict[str, Any] | None:
    system_prompt = _build_structured_router_prompt(
        rules=rules,
        screen=screen,
        allowed_actions=allowed_actions,
        option_count=option_count,
        screen_state=screen_state,
        source=source,
    )
    compact_prompt = _build_compact_ollama_prompt(
        screen=screen,
        allowed_actions=allowed_actions,
        option_count=option_count,
        screen_state=screen_state,
        source=source,
    )
    parsed, served_layer = _call_structured_llm_cascade(
        primary_provider=llm_provider,
        system_prompt=system_prompt,
        compact_prompt=compact_prompt,
        utterance=cleaned,
        history=history,
    )
    if parsed is None:
        return None
    return _evaluate_llm_structured_result(
        parsed=parsed,
        screen=screen,
        language=language,
        option_count=option_count,
        layer=served_layer,
        source=source,
    )


def _is_question_like(cleaned: str, lower: str) -> bool:
    return cleaned.endswith(("?", "؟")) or any(lower.startswith(prefix) for prefix in QUESTION_PREFIXES)


def _try_layer1_fast_path(
    *,
    cleaned: str,
    lower: str,
    screen: str,
    language: str,
    option_count: int,
) -> dict[str, Any] | None:
    if _is_question_like(cleaned, lower):
        return None
    fast = interpret_voter_utterance(
        utterance=cleaned,
        screen=screen,
        language=language,
        option_count=option_count,
        min_cnic_digits=MIN_PARTIAL_CNIC_DIGITS,
    )
    if fast["action"] == "CLARIFY" or fast["confidence"] < MIN_ACTION_CONFIDENCE:
        return None
    return _build_route_envelope(
        mode="ACTION",
        action=fast["action"],
        payload=fast["payload"],
        en=fast["spoken_feedback_en"],
        ur=fast["spoken_feedback_ur"],
        confidence=fast["confidence"],
        layer="layer1_deterministic",
        language=fast.get("language", language),
        topic_id=f"action_{fast['action'].lower()}",
    )


def _try_chat_drawer_faq_fast_path(
    *,
    cleaned: str,
    lower: str,
    screen: str,
    language: str,
    option_count: int,
    history: list[dict[str, str]],
    best_topic: dict[str, Any] | None,
    best_score: float,
) -> dict[str, Any] | None:
    """Fast-path (<10ms) high-confidence curated voting FAQs in chat_drawer without calling LLM.

    Greetings, chitchat, screen-state questions, multi-turn follow-ups with history, and imperative
    chat-to-action commands intentionally bypass this fast-path so Layer-3 LLM handles them conversationally.
    """
    if best_topic is None or best_score < STRONG_TOPIC_MATCH_SCORE:
        return None
    topic_id = str(best_topic.get("id") or "")
    if topic_id in CHAT_DRAWER_NON_FAQ_TOPICS:
        return None
    if history and any(cue in lower for cue in FOLLOWUP_HISTORY_CUES):
        return None
    if not _is_question_like(cleaned, lower):
        fast = interpret_voter_utterance(
            utterance=cleaned,
            screen=screen,
            language=language,
            option_count=option_count,
            min_cnic_digits=MIN_PARTIAL_CNIC_DIGITS,
        )
        if fast["action"] != "CLARIFY" and fast["confidence"] >= MIN_ACTION_CONFIDENCE:
            return None
    return _build_route_envelope(
        mode="ANSWER",
        action=None,
        payload={},
        en=best_topic["en"],
        ur=best_topic["ur"],
        confidence=min(0.95, 0.7 + best_score * 0.05),
        layer="layer2_curated_rules",
        language=language,
        topic_id=topic_id,
    )


def _try_layer2_curated(
    *,
    rules: dict[str, Any],
    screen: str,
    lower: str,
    language: str,
    best_topic: dict[str, Any] | None,
    best_score: float,
) -> dict[str, Any] | None:
    screen_guide = rules.get("screen_guidance", {}).get(screen) or rules["screen_guidance"]["PRE_VOTING_LOGIN"]
    if any(re.search(pattern, lower) for pattern in CURRENT_SCREEN_PATTERNS):
        return _build_route_envelope(
            mode="ANSWER",
            action=None,
            payload={},
            en=screen_guide["en"],
            ur=screen_guide["ur"],
            confidence=0.95,
            layer="layer2_curated_rules",
            language=language,
            topic_id=f"screen_guidance_{screen.lower()}",
        )
    if best_topic is not None and best_score >= STRONG_TOPIC_MATCH_SCORE:
        return _build_route_envelope(
            mode="ANSWER",
            action=None,
            payload={},
            en=best_topic["en"],
            ur=best_topic["ur"],
            confidence=min(0.95, 0.7 + best_score * 0.05),
            layer="layer2_curated_rules",
            language=language,
            topic_id=best_topic["id"],
        )
    return None


def _route_chat_drawer_primary(
    *,
    cleaned: str,
    lower: str,
    screen: str,
    language: str,
    option_count: int,
    history: list[dict[str, str]],
    best_topic: dict[str, Any] | None,
    best_score: float,
    has_live_llm: bool,
    layer3_kwargs: dict[str, Any],
) -> dict[str, Any] | None:
    faq_fast = _try_chat_drawer_faq_fast_path(
        cleaned=cleaned,
        lower=lower,
        screen=screen,
        language=language,
        option_count=option_count,
        history=history,
        best_topic=best_topic,
        best_score=best_score,
    )
    if faq_fast is not None:
        return faq_fast
    if has_live_llm:
        return _try_layer3_route(**layer3_kwargs)
    return None


def route_voter_utterance(
    *,
    utterance: str,
    screen: str = "PRE_VOTING_LOGIN",
    language: str = "ur",
    option_count: int = 9,
    source: str = "voice_command",
    screen_state: dict[str, Any] | None = None,
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Unified 3-Layer Hybrid Voice Brain (EVOT-88): Layer 1 Deterministic -> Layer 2 Curated -> Layer 3 Structured LLM.

    - In `voice_command` mode (live booth mic): runs fast <5ms Layer 1 deterministic actions -> Layer 2 -> Layer 3.
    - In `chat_drawer` mode (interactive Help Assistant): fast-paths high-confidence curated voting FAQs (<10ms)
      before LLM, while routing greetings, chitchat, screen_state questions, multi-turn history follow-ups,
      and natural Chat-to-Action commands directly to Layer 3 LLM.
    Zero DB or file logging of voter utterances (ADR-012).
    """
    rules = load_voting_rules()
    policies = load_screen_policies()
    allowed_actions = list((policies.get(screen) or policies["PRE_VOTING_LOGIN"])["allowed_actions"])
    if source == "chat_drawer":
        allowed_actions = [a for a in allowed_actions if a != "OPEN_CHATBOT"]
    cleaned = utterance.strip()
    lower = cleaned.lower()
    tokens = {t.strip(".,!؟?۔'\"") for t in re.split(r"\s+", lower) if t.strip(".,!؟?۔'\"")}
    turns = history or []

    # Guard 0: Strict Partisan Neutrality Guard (checked BEFORE every layer & LLM)
    if any(re.search(pattern, lower) for pattern in PARTISAN_PATTERNS):
        refusal = rules["partisan_refusal"]
        return _build_route_envelope(
            mode="ANSWER",
            action=None,
            payload={},
            en=refusal["en"],
            ur=refusal["ur"],
            confidence=1.0,
            layer="partisan_guard",
            language=language,
            topic_id="partisan_refusal",
            refused_partisan=True,
        )

    best_topic, best_score = _best_scored_topic(lower, tokens, rules.get("topics", []))
    llm_provider = get_active_llm_provider()
    has_live_llm = llm_provider != "none" or get_fallback_llm_provider() != "none"
    layer3_kwargs = {
        "llm_provider": llm_provider,
        "rules": rules,
        "screen": screen,
        "allowed_actions": allowed_actions,
        "option_count": option_count,
        "screen_state": screen_state or {},
        "source": source,
        "cleaned": cleaned,
        "history": turns,
        "language": language,
    }

    if source == "chat_drawer":
        drawer_res = _route_chat_drawer_primary(
            cleaned=cleaned,
            lower=lower,
            screen=screen,
            language=language,
            option_count=option_count,
            history=turns,
            best_topic=best_topic,
            best_score=best_score,
            has_live_llm=has_live_llm,
            layer3_kwargs=layer3_kwargs,
        )
        if drawer_res is not None:
            return drawer_res
    else:
        fast_res = _try_layer1_fast_path(
            cleaned=cleaned,
            lower=lower,
            screen=screen,
            language=language,
            option_count=option_count,
        )
        if fast_res is not None:
            return fast_res

    curated = _try_layer2_curated(
        rules=rules,
        screen=screen,
        lower=lower,
        language=language,
        best_topic=best_topic,
        best_score=best_score,
    )
    if curated is not None:
        return curated

    if source != "chat_drawer" and has_live_llm:
        evaluated = _try_layer3_route(**layer3_kwargs)
        if evaluated is not None:
            return evaluated

    return _build_soft_or_clarify_fallback(best_topic=best_topic, best_score=best_score, language=language)


def _build_soft_or_clarify_fallback(
    *,
    best_topic: dict[str, Any] | None,
    best_score: float,
    language: str,
) -> dict[str, Any]:
    if best_topic is not None and best_score >= SOFT_TOPIC_MATCH_SCORE:
        return _build_route_envelope(
            mode="ANSWER",
            action=None,
            payload={},
            en=best_topic["en"],
            ur=best_topic["ur"],
            confidence=0.72,
            layer="layer2_curated_rules",
            language=language,
            topic_id=best_topic["id"],
        )

    return _build_route_envelope(
        mode="CLARIFY",
        action="CLARIFY",
        payload={},
        en="I did not clearly catch that. Say a command like repeat, back, confirm, or ask a voting question.",
        ur="مجھے آپ کی بات واضح سمجھ نہیں آئی۔ دوبارہ، واپس، تصدیق بولیں یا ووٹنگ کے بارے میں کوئی سوال پوچھیں۔",
        confidence=0.35,
        layer="fallback",
        language=language,
        topic_id="clarify_fallback",
    )
