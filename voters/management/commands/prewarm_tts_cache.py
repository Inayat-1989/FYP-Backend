from django.core.management.base import BaseCommand

from elections.selectors import get_active_open_election
from voters.views import synthesize_or_load_tts_mp3

URDU_DIGITS = ["صفر", "ایک", "دو", "تین", "چار", "پانچ", "چھ", "سات", "آٹھ", "نو"]
ENGLISH_DIGITS = ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9"]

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
]


class Command(BaseCommand):
    help = "Pre-warm disk-cached Urdu and English MP3 clips (digits 0-9 + core booth prompts) for zero-lag playback."

    def handle(self, *args, **options):
        items: list[tuple[str, str]] = []
        items.extend(("ur", d) for d in URDU_DIGITS)
        items.extend(("en", d) for d in ENGLISH_DIGITS)
        items.extend(("ur", f"{d} ہٹا دیا گیا") for d in URDU_DIGITS)
        items.extend(("en", f"Deleted {d}") for d in ENGLISH_DIGITS)
        items.extend(CORE_PHRASES)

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

        cached_count = 0
        for lang, text in items:
            synthesize_or_load_tts_mp3(text=text, lang=lang)
            cached_count += 1

        self.stdout.write(self.style.SUCCESS(f"Pre-warmed {cached_count} Urdu/English TTS MP3 clips on disk."))
