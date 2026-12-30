import time

from django.core.management.base import BaseCommand

from ai_assistant.brain import load_voting_rules
from elections.selectors import get_active_open_election
from voters.views import synthesize_or_load_tts_mp3

URDU_DIGITS = ["صفر", "ایک", "دو", "تین", "چار", "پانچ", "چھ", "سات", "آٹھ", "نو"]
ENGLISH_DIGITS = ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9"]
ENGLISH_DIGIT_WORDS = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]
NETWORK_SYNTH_THRESHOLD_SECONDS = 0.2
PREWARM_PACE_DELAY_SECONDS = 0.15

CORE_PHRASES: list[tuple[str, str]] = [
    # Urdu core booth phrases (natural Pakistani Urdu, phonetic key names for ur-PK-UzmaNeural)
    ("ur", "صرف صفر سے نو تک کے ہندسے درج کریں۔"),
    ("ur", "شناختی کارڈ خانہ پہلے سے خالی ہے۔"),
    ("ur", "شناختی کارڈ خانہ پہلے سے خالی ہے، براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر درج کریں۔"),
    ("ur", "شناختی کارڈ نمبر مٹا دیا گیا ہے۔ براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر دوبارہ درج کریں۔"),
    ("ur", "تصدیق کا بٹن دبایا گیا، آپ کا شناختی کارڈ چیک کیا جا رہا ہے۔"),
    (
        "ur",
        "معذرت، آپ کا شناختی کارڈ بصارت سے محروم یا معذور ووٹر کے طور پر درج نہیں ہے، "
        "اس لیے آپ لاگ ان نہیں کر سکتے۔",
    ),
    ("ur", "یہ شناختی کارڈ نمبر ووٹر ریکارڈ میں موجود نہیں ہے۔ براہ کرم نمبر چیک کر کے دوبارہ درج کریں۔"),
    ("ur", "یہ شناختی کارڈ ریکارڈ وفات شدہ کے طور پر درج ہے، اس لیے لاگ ان ممکن نہیں۔"),
    ("ur", "آپ کا فنگر پرنٹ ابھی رجسٹر نہیں ہوا۔ براہ کرم پولنگ افسر سے اپنا فنگر پرنٹ رجسٹر کروائیں۔"),
    (
        "ur",
        "آپ کا شناختی کارڈ اہل ہے، لیکن اس لیپ ٹاپ پر آپ کا فنگر پرنٹ ابھی رجسٹر نہیں ہوا۔ "
        "براہ کرم پولنگ افسر سے فنگر پرنٹ رجسٹر کروائیں۔",
    ),
    ("ur", "پانچ ہندسے مکمل ہو گئے۔"),
    ("ur", "بارہ ہندسے مکمل ہو گئے، ایک ہندسہ باقی ہے۔"),
    ("ur", "تیرہ ہندسے مکمل ہو گئے، تصدیق کے لیے انٹر بٹن دبائیں۔"),
    ("ur", "تیرہ ہندسے پہلے ہی مکمل ہو چکے ہیں۔ تصدیق کے لیے انٹر بٹن دبائیں یا مٹانے کے لیے اسکیپ دبائیں۔"),
    ("ur", "آخری ہندسہ مٹا دیا گیا۔"),
    ("ur", "تصدیق کر دی گئی ہے۔"),
    ("ur", "منسوخ کر دیا گیا۔"),
    # Urdu Stage-1 & Stage-2 login prompts and controls
    (
        "ur",
        "السلام علیکم! قومی ای ووٹنگ سسٹم میں خوش آمدید۔ "
        "براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر درج کریں اور انٹر بٹن دبائیں، "
        "تاکہ آپ کے فنگر پرنٹ کی تصدیق کی جا سکے۔ "
        "انگریزی زبان کے لیے ٹیب، دوبارہ سننے کے لیے آر، اور نمبر مٹانے کے لیے اسکیپ بٹن دبائیں۔",
    ),
    (
        "ur",
        "براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر ایک ایک ہندسہ کر کے درج کریں یا بولیں، "
        "اور ہر ہندسے کے بعد تھوڑا رکیں۔",
    ),
    ("ur", "زبان اردو منتخب کر لی گئی ہے۔"),
    ("ur", "آواز آن ہو گئی ہے۔"),
    ("ur", "مائیک بند کر دیا گیا۔"),
    ("ur", "مائیک آن کر دیا گیا۔ اب آپ بول کر کنٹرول کر سکتے ہیں۔"),
    ("ur", "ہائی کنٹراسٹ موڈ آن ہو گیا۔"),
    ("ur", "عام کلر موڈ بحال ہو گیا۔"),
    ("ur", "اسپیکر ایکو سیف موڈ فعال ہو گیا۔ آواز چلتے وقت مائیک خودکار رکے گا۔"),
    ("ur", "ہیڈ فون موڈ فعال ہو گیا۔ آپ بول کر کسی بھی وقت آواز روک سکتے ہیں۔"),
    ("ur", "ووٹنگ مددگار کھل گیا ہے۔ اپنا سوال بولیں یا لکھیں۔ بند کرنے کے لیے اسکیپ دبائیں۔"),
    ("ur", "مددگار بند کر دیا گیا۔ آپ واپس ووٹنگ اسکرین پر ہیں۔"),
    ("ur", "فنگر پرنٹ کی تصدیق کامیاب ہو گئی۔"),
    ("ur", "ووٹنگ شروع کرنے کے لیے انٹر دبائیں یا ووٹ دیں بولیں۔ مدد کے لیے ایف ون دبائیں۔"),
    ("ur", "آپ کے دونوں ووٹ محفوظ ہو چکے ہیں۔ باہر نکلنے کے لیے انٹر یا ایل دبائیں۔"),
    ("ur", "اس انتخاب کی تصدیق کے لیے انٹر دبائیں یا ہاں بولیں، یا تبدیلی کے لیے اسکیپ دبائیں۔"),
    ("ur", "اپنا خفیہ ووٹ حتمی طور پر کاسٹ کرنے کے لیے انٹر دبائیں یا تصدیق بولیں، یا واپس جانے کے لیے اسکیپ دبائیں۔"),
    ("ur", "آپ کا ووٹ کامیابی سے محفوظ ہو چکا ہے۔ فوراً لاگ آؤٹ کرنے کے لیے انٹر یا ایل دبائیں۔"),
    (
        "ur",
        "شکریہ۔ آپ کا قومی اور صوبائی اسمبلی کا ووٹ مکمل رازداری کے ساتھ کامیابی سے کاسٹ ہو چکا ہے۔ "
        "حفاظتی وجوہات کی بنا پر دس سیکنڈ میں خودکار لاگ آؤٹ ہو جائے گا، یا فوراً باہر نکلنے کے لیے انٹر دبائیں۔",
    ),
    ("ur", "توجہ فرمائیں: آپ کے ووٹنگ سیشن میں دو منٹ باقی ہیں۔"),
    ("ur", "فوری توجہ: آپ کے ووٹنگ سیشن میں صرف تیس سیکنڈ باقی ہیں۔ براہ کرم اپنا ووٹ مکمل کریں۔"),
    ("ur", "آپ کا ووٹنگ سیشن محفوظ طریقے سے بند ہو گیا ہے۔ اگلا ووٹر اپنا شناختی کارڈ نمبر درج کر سکتا ہے۔"),
    (
        "ur",
        "آپ کا ووٹنگ سیشن وقت مکمل ہونے پر خودکار طور پر بند ہو گیا ہے۔ "
        "اگلا ووٹر اپنا شناختی کارڈ نمبر درج کر سکتا ہے۔",
    ),
    (
        "ur",
        "آپ کا قومی اسمبلی کا ووٹ پہلے ہی محفوظ ہے۔ "
        "اب آپ کو براہ راست صوبائی اسمبلی کے بیلٹ پیپر پر لے جایا جا رہا ہے۔",
    ),
    (
        "ur",
        "آپ کا صوبائی اسمبلی کا ووٹ پہلے ہی محفوظ ہے۔ "
        "اب آپ کو براہ راست قومی اسمبلی کے بیلٹ پیپر پر لے جایا جا رہا ہے۔",
    ),
    ("ur", "خوش آمدید۔ آپ کا ووٹنگ سیشن قومی اسمبلی کے بیلٹ پیپر سے دوبارہ شروع کیا جا رہا ہے۔"),
    ("ur", "ووٹنگ بوتھ بند کیا جا رہا ہے۔"),
    # Urdu closed-election prompts
    (
        "ur",
        "السلام علیکم! اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ "
        "براہ کرم پولنگ افسر کا انتظار کریں۔ انگریزی زبان کے لیے ٹیب یا دوبارہ سننے کے لیے آر بٹن دبائیں۔",
    ),
    (
        "ur",
        "اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ "
        "براہ کرم پولنگ افسر کا انتظار کریں۔ انگریزی زبان کے لیے ٹیب یا دوبارہ سننے کے لیے آر بٹن دبائیں۔",
    ),
    ("ur", "اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ براہ کرم پولنگ افسر کا انتظار کریں۔"),
    ("ur", "اس الیکشن میں فی الحال ووٹنگ کھلی نہیں ہے۔"),
    # English core booth phrases
    ("en", "Only numbers 0 to 9 are allowed in the CNIC box."),
    ("en", "The CNIC box is already empty."),
    ("en", "The CNIC box is already empty. Please enter your 13-digit CNIC number."),
    ("en", "CNIC cleared. Please enter your 13-digit CNIC number again."),
    ("en", "Verify button pressed. Checking your CNIC in the voter registry."),
    ("en", "You are not registered as a disabled or visually impaired voter and cannot log in."),
    ("en", "Your CNIC was not found in the voter registry. Please check and try again."),
    ("en", "This national identity record is marked deceased and cannot vote."),
    ("en", "Your fingerprint is not enrolled yet. Please ask a polling operator to enroll it."),
    (
        "en",
        "Your CNIC is eligible, but your laptop fingerprint is not enrolled yet. "
        "Please ask the polling officer to enroll your fingerprint.",
    ),
    ("en", "All 13 digits entered. Press Enter to verify and scan your fingerprint."),
    ("en", "All 13 digits are already entered. Press Enter to verify or Escape to clear."),
    ("en", "Deleted the last digit."),
    ("en", "Confirmed."),
    ("en", "Cancelled."),
    # English Stage-1 & Stage-2 login prompts and controls
    (
        "en",
        "Voter Sign In screen. "
        "Please enter your 13-digit CNIC number and press Enter to verify with your fingerprint. "
        "Press Tab to switch to Urdu, R to repeat, or Escape to clear.",
    ),
    (
        "en",
        "Please enter or speak your 13-digit CNIC one number at a time, and pause briefly between each digit.",
    ),
    ("en", "Language switched to English."),
    ("en", "Voice guidance unmuted."),
    ("en", "Microphone paused."),
    ("en", "Microphone active. Voice commands enabled."),
    ("en", "High contrast mode enabled."),
    ("en", "Standard contrast restored."),
    ("en", "Speaker Echo-Safe mode enabled. Microphone pauses while voice speaks."),
    ("en", "Headphone Barge-In mode enabled. Speaking immediately interrupts voice playback."),
    ("en", "Voting Help Assistant is open. Speak or type your question. Press Escape to close."),
    ("en", "Assistant closed. Returning to your voting screen."),
    ("en", "Fingerprint verified successfully."),
    ("en", "Press Enter or say Vote Now to begin voting. Press F1 anytime for help."),
    ("en", "Both votes are recorded. Press Enter or L to sign out."),
    ("en", "Press Enter or say Yes to confirm this choice, or press Escape to change."),
    ("en", "Press Enter or say Confirm to cast your secret ballot, or press Escape to go back."),
    ("en", "Your vote is safely recorded. Press Enter or L to sign out immediately."),
    (
        "en",
        "Thank you. Your National Assembly and Provincial Assembly votes have been cast securely and anonymously. "
        "You will be signed out automatically in 10 seconds, or press Enter to exit now.",
    ),
    ("en", "Attention: Two minutes remaining in your voting session."),
    ("en", "Urgent notice: Only thirty seconds remaining in your voting session. Please complete your vote."),
    (
        "en",
        "Your National Assembly vote is already recorded. Taking you directly to your Provincial Assembly ballot.",
    ),
    (
        "en",
        "Your Provincial Assembly vote is already recorded. Taking you directly to your National Assembly ballot.",
    ),
    ("en", "Welcome back. Resuming your voting session at the National Assembly ballot."),
    ("en", "Closing your voting booth session."),
    # English closed-election prompts
    (
        "en",
        "Voter Sign In screen. No election is currently open for voting. "
        "Please wait for the polling officer. Press Tab for Urdu or R to repeat.",
    ),
    (
        "en",
        "No election is currently open for voting. Please wait for the polling officer. "
        "Press Tab for Urdu or R to repeat.",
    ),
    ("en", "No election is currently open for voting. Please wait for the polling officer."),
    ("en", "Voting is not currently open. Please check with a polling officer."),
    ("en", "Voting is not currently open for this election."),
]


def _extract_bilingual_pairs(mapping: object) -> list[tuple[str, str]]:
    if not isinstance(mapping, dict):
        return []
    pairs: list[tuple[str, str]] = []
    for lang in ("ur", "en"):
        text = str(mapping.get(lang, "")).strip()
        if text:
            pairs.append((lang, text))
    return pairs


def _collect_voting_rule_phrases() -> list[tuple[str, str]]:
    rules = load_voting_rules()
    phrases: list[tuple[str, str]] = []
    for key in ("partisan_refusal", "out_of_scope"):
        phrases.extend(_extract_bilingual_pairs(rules.get(key)))
    screen_guidance = rules.get("screen_guidance")
    if isinstance(screen_guidance, dict):
        for entry in screen_guidance.values():
            phrases.extend(_extract_bilingual_pairs(entry))
    topics = rules.get("topics")
    if isinstance(topics, list):
        for topic in topics:
            phrases.extend(_extract_bilingual_pairs(topic))
    return phrases


def _warm_one_clip(pair: tuple[str, str]) -> tuple[str, str | None]:
    lang, text = pair
    try:
        synthesize_or_load_tts_mp3(text=text, lang=lang)
    except Exception as exc:  # noqa: BLE001
        return lang, str(exc)
    return lang, None


class Command(BaseCommand):
    help = "Pre-warm disk-cached Urdu and English MP3 clips (digits 0-9 + core booth prompts) for zero-lag playback."

    def handle(self, *args, **options):
        items: list[tuple[str, str]] = []
        items.extend(("ur", d) for d in URDU_DIGITS)
        items.extend(("en", d) for d in ENGLISH_DIGITS)
        items.extend(("en", w) for w in ENGLISH_DIGIT_WORDS)
        items.extend(("ur", f"{d} ہٹا دیا گیا") for d in URDU_DIGITS)
        items.extend(("en", f"Deleted {d}") for d in ENGLISH_DIGITS)
        items.extend(("en", f"Deleted {w}") for w in ENGLISH_DIGIT_WORDS)
        items.extend(CORE_PHRASES)
        items.extend(_collect_voting_rule_phrases())

        open_election = get_active_open_election()
        if open_election is not None:
            items.append(
                (
                    "ur",
                    f"السلام علیکم! قومی ای ووٹنگ سسٹم، {open_election.title_ur or open_election.title} میں خوش آمدید۔ "
                    "براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر درج کریں اور انٹر بٹن دبائیں "
                    "تاکہ آپ کے فنگر پرنٹ کی تصدیق کی جا سکے۔ "
                    "انگریزی زبان کے لیے ٹیب، دوبارہ سننے کے لیے آر، اور نمبر مٹانے کے لیے اسکیپ بٹن دبائیں۔",
                ),
            )
            items.append(
                (
                    "en",
                    f"Voter Sign In screen for {open_election.title}. "
                    "Please enter your 13-digit CNIC number and press Enter to verify with your fingerprint. "
                    "Press Tab to switch to Urdu, R to repeat, or Escape to clear.",
                ),
            )

        unique_items = list(dict.fromkeys(items))
        cached_count = 0
        failed_count = 0

        for lang, text in unique_items:
            t0 = time.monotonic()
            lang_out, err = _warm_one_clip((lang, text))
            if err is None:
                cached_count += 1
                # Gentle pacing only when a clip actually hit upstream network synthesis
                if time.monotonic() - t0 > NETWORK_SYNTH_THRESHOLD_SECONDS:
                    time.sleep(PREWARM_PACE_DELAY_SECONDS)
            else:
                failed_count += 1
                self.stderr.write(self.style.WARNING(f"Skipped TTS prewarm clip ({lang_out}): {err}"))

        self.stdout.write(
            self.style.SUCCESS(
                f"Pre-warmed {cached_count} Urdu/English TTS MP3 clips on disk ({failed_count} skipped).",
            ),
        )
