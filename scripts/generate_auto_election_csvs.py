"""Generate complete, strictly reconciled CSV datasets for an automatic election.

Dataset specification:
- 7 National Assembly (NA) constituencies: NA-201 .. NA-207 (7 NA ballots)
- 31 Provincial Assembly (PA) constituencies: PP-201 .. PP-231 (31 PA ballots)
  Split across the 7 NAs as 5, 5, 5, 4, 4, 4, 4 (total = 31 PAs).
- 31 Block Codes: BLK-AUTO-01 .. BLK-AUTO-31 (1 block per PA, balanced NA == PA counts)
- 500 Eligible Disabled Voters (4 blocks x 17 + 27 blocks x 16 = 500 voters)
  Unique 13-digit CNICs, unique (block_code, serial_number), bilingual EN + UR names.
- 6 Political Parties & Electoral Symbols (bilingual EN + UR)
- 152 Candidates (4 per constituency across all 7 NA + 31 PA = 38 ballots)
- 38 Accessible Polling Stations (7 NA + 31 PA)
- 62 Non-overlapping Polling Station Serial Ranges (31 NA + 31 PA, covering 1..100)

Running this script ONLY writes CSV files to `scripts/auto_election_data/` and does
NOT touch the database.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent / "auto_election_data"
TOTAL_PA_COUNT = 31
TOTAL_VOTERS = 500
LARGE_BLOCK_COUNT = 4
LARGE_BLOCK_VOTERS = 17
BASE_BLOCK_VOTERS = 16
CANDIDATES_PER_CONSTITUENCY = 4

# 7 NA constituencies -> (code, name_en, name_ur, district, pa_count)
NA_DEFINITIONS: list[tuple[str, str, str, str, int]] = [
    ("NA-201", "Lahore Central I", "لاہور وسطی اول", "Lahore", 5),
    ("NA-202", "Lahore East II", "لاہور مشرقی دوم", "Lahore", 5),
    ("NA-203", "Lahore South III", "لاہور جنوبی سوم", "Lahore", 5),
    ("NA-204", "Lahore West IV", "لاہور مغربی چہارم", "Lahore", 4),
    ("NA-205", "Lahore North V", "لاہور شمالی پنجم", "Lahore", 4),
    ("NA-206", "Lahore Model Town VI", "لاہور ماڈل ٹاؤن ششم", "Lahore", 4),
    ("NA-207", "Lahore Cantonment VII", "لاہور کینٹ ہفتم", "Lahore", 4),
]

PA_AREA_NAMES: list[tuple[str, str]] = [
    ("Anarkali", "انارکلی"),
    ("Mall Road", "مال روڈ"),
    ("Mozang", "مزنگ"),
    ("Ichhra", "اچھرہ"),
    ("Shadman", "شادمان"),
    ("Dharampura", "دھرم پورہ"),
    ("Mughalpura", "مغلپورہ"),
    ("Harbanspura", "ہربنس پورہ"),
    ("Baghbanpura", "باغبانپورہ"),
    ("Shalimar", "شالیمار"),
    ("Johar Town", "جوہر ٹاؤن"),
    ("Township", "ٹاؤن شپ"),
    ("Faisal Town", "فیصل ٹاؤن"),
    ("Wapda Town", "واپڈا ٹاؤن"),
    ("Valencia", "ویلنشیا"),
    ("Samanabad", "سمن آباد"),
    ("Sabzazar", "سبزہ زار"),
    ("Iqbal Town", "اقبال ٹاؤن"),
    ("Gulshan-e-Ravi", "گلشن راوی"),
    ("Shahdara", "شاہدرہ"),
    ("Badami Bagh", "بادامی باغ"),
    ("Misri Shah", "مصری شاہ"),
    ("Data Nagar", "داتا نگر"),
    ("Model Town A", "ماڈل ٹاؤن اے"),
    ("Model Town B", "ماڈل ٹاؤن بی"),
    ("Garden Town", "گارڈن ٹاؤن"),
    ("Gulberg", "گلبرگ"),
    ("Cavalry Ground", "کیولری گراؤنڈ"),
    ("Walton", "والٹن"),
    ("Defence Phase 1", "ڈیفنس فیز 1"),
    ("Askari Sector", "عسکری سیکٹر"),
]

# 6 Political Parties + Electoral Symbols
PARTIES: list[tuple[str, str, str, str, str, str, str]] = [
    ("AUTO-CPP", "Civic Progress Party", "شہری ترقی پارٹی", "CPP", "SYM-AUTO-01", "Kite", "پتنگ"),
    ("AUTO-URP", "Unity Reform Party", "اتحاد اصلاح پارٹی", "URP", "SYM-AUTO-02", "Umbrella", "چھتری"),
    ("AUTO-FVP", "Future Vision Party", "مستقبل ویژن پارٹی", "FVP", "SYM-AUTO-03", "Scale", "ترازو"),
    ("AUTO-PJP", "Pakistan Justice Party", "پاکستان انصاف پارٹی", "PJP", "SYM-AUTO-04", "Star", "ستارہ"),
    ("AUTO-AWP", "Awami Welfare Party", "عوامی فلاح پارٹی", "AWP", "SYM-AUTO-05", "Crescent", "ہلال"),
    ("AUTO-GDP", "Green Development Party", "سبز ترقی پارٹی", "GDP", "SYM-AUTO-06", "Wheat", "گندم"),
]

FIRST_NAMES: list[tuple[str, str]] = [
    ("Ahmed", "احمد"),
    ("Bilal", "بلال"),
    ("Usman", "عثمان"),
    ("Hamza", "حمزہ"),
    ("Hassan", "حسن"),
    ("Hussain", "حسین"),
    ("Zain", "زین"),
    ("Saad", "سعد"),
    ("Talha", "طلحہ"),
    ("Farhan", "فرحان"),
    ("Imran", "عمران"),
    ("Kamran", "کامران"),
    ("Salman", "سلمان"),
    ("Danish", "دانش"),
    ("Kashif", "کاشف"),
    ("Tariq", "طارق"),
    ("Nadeem", "ندیم"),
    ("Waseem", "وسیم"),
    ("Faisal", "فیصل"),
    ("Adnan", "عدنان"),
    ("Ayesha", "عائشہ"),
    ("Fatima", "فاطمہ"),
    ("Zainab", "زینب"),
    ("Maryam", "مریم"),
    ("Sana", "ثنا"),
    ("Hira", "حرا"),
    ("Nadia", "نادیہ"),
    ("Sadia", "سعدیہ"),
    ("Amina", "آمنہ"),
    ("Khadija", "خدیجہ"),
    ("Rabia", "رابعہ"),
    ("Bushra", "بشریٰ"),
    ("Farah", "فرح"),
    ("Hina", "حنا"),
    ("Saba", "صبا"),
    ("Mahnoor", "ماہ نور"),
    ("Kiran", "کرن"),
    ("Sidra", "سدرہ"),
    ("Nimra", "نمرہ"),
    ("Anam", "انعم"),
]

LAST_NAMES: list[tuple[str, str]] = [
    ("Khan", "خان"),
    ("Malik", "ملک"),
    ("Raza", "رضا"),
    ("Mahmood", "محمود"),
    ("Siddiqui", "صدیقی"),
    ("Qureshi", "قریشی"),
    ("Chaudhry", "چوہدری"),
    ("Butt", "بٹ"),
    ("Sheikh", "شیخ"),
    ("Mirza", "مرزا"),
    ("Awan", "اعوان"),
    ("Bhatti", "بھٹی"),
    ("Gillani", "گیلانی"),
    ("Hussain", "حسین"),
    ("Iqbal", "اقبال"),
    ("Javed", "جاوید"),
    ("Nawaz", "نواز"),
    ("Rashid", "رشید"),
    ("Saeed", "سعید"),
    ("Zafar", "ظفر"),
]


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _build_pa_records() -> tuple[list[dict[str, object]], dict[str, int]]:
    if sum(item[4] for item in NA_DEFINITIONS) != TOTAL_PA_COUNT:
        raise ValueError("NA_DEFINITIONS must sum to exactly 31 PA constituencies.")

    pa_voter_counts = [
        LARGE_BLOCK_VOTERS if idx < LARGE_BLOCK_COUNT else BASE_BLOCK_VOTERS
        for idx in range(TOTAL_PA_COUNT)
    ]
    if sum(pa_voter_counts) != TOTAL_VOTERS:
        raise ValueError("Voter distribution across blocks must sum to 500.")

    pa_records: list[dict[str, object]] = []
    na_voter_totals: dict[str, int] = {na[0]: 0 for na in NA_DEFINITIONS}

    pa_idx = 0
    for na_code, _na_name, _na_name_ur, district, pa_count in NA_DEFINITIONS:
        for _ in range(pa_count):
            area_en, area_ur = PA_AREA_NAMES[pa_idx]
            voters_in_pa = pa_voter_counts[pa_idx]
            na_voter_totals[na_code] += voters_in_pa
            pa_records.append(
                {
                    "pa_code": f"PP-{201 + pa_idx}",
                    "pa_name": f"Lahore {area_en}",
                    "pa_name_ur": f"لاہور {area_ur}",
                    "parent_na_code": na_code,
                    "district": district,
                    "area_en": area_en,
                    "area_ur": area_ur,
                    "block_code": f"BLK-AUTO-{pa_idx + 1:02d}",
                    "voter_count": voters_in_pa,
                },
            )
            pa_idx += 1
    return pa_records, na_voter_totals


def _build_constituency_rows(
    pa_records: list[dict[str, object]],
    na_voter_totals: dict[str, int],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        {
            "code": na_code,
            "name": na_name,
            "name_ur": na_name_ur,
            "assembly_type": "NATIONAL",
            "parent_na_code": "",
            "province": "Punjab",
            "district": district,
            "expected_eligible_voters": na_voter_totals[na_code],
        }
        for na_code, na_name, na_name_ur, district, _ in NA_DEFINITIONS
    ]
    rows.extend(
        {
            "code": pa["pa_code"],
            "name": pa["pa_name"],
            "name_ur": pa["pa_name_ur"],
            "assembly_type": "PROVINCIAL",
            "parent_na_code": pa["parent_na_code"],
            "province": "Punjab",
            "district": pa["district"],
            "expected_eligible_voters": pa["voter_count"],
        }
        for pa in pa_records
    )
    return rows


def _build_candidate_rows(pa_records: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    all_const_codes = [na[0] for na in NA_DEFINITIONS] + [str(pa["pa_code"]) for pa in pa_records]
    cand_seq = 0
    for c_idx, const_code in enumerate(all_const_codes):
        for pos in range(1, CANDIDATES_PER_CONSTITUENCY + 1):
            party = PARTIES[(c_idx + pos - 1) % len(PARTIES)]
            first_en, first_ur = FIRST_NAMES[cand_seq % len(FIRST_NAMES)]
            last_en, last_ur = LAST_NAMES[(cand_seq // len(FIRST_NAMES) + pos) % len(LAST_NAMES)]
            rows.append(
                {
                    "constituency_code": const_code,
                    "full_name": f"{first_en} {last_en} ({const_code})",
                    "full_name_ur": f"{first_ur} {last_ur}",
                    "party_code": party[0],
                    "symbol_code": party[4],
                    "symbol_name": party[5],
                    "symbol_name_ur": party[6],
                    "ballot_position": pos,
                },
            )
            cand_seq += 1
    return rows


def _build_polling_station_rows(pa_records: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        {
            "code": f"PS-AUTO-{na_code.replace('-', '')}",
            "name": f"Accessible Model Center {na_code}",
            "name_ur": f"قابل رسائی ماڈل سینٹر {na_name_ur}",
            "province": "Punjab",
            "city": "Lahore",
            "address": f"{na_name}, Lahore",
            "is_accessible_venue": "true",
            "booth_count": 3,
            "constituency_code": na_code,
        }
        for na_code, na_name, na_name_ur, _district, _ in NA_DEFINITIONS
    ]
    rows.extend(
        {
            "code": f"PS-AUTO-{str(pa['pa_code']).replace('-', '')}",
            "name": f"Accessible Polling Center {pa['pa_code']} ({pa['area_en']})",
            "name_ur": f"قابل رسائی پولنگ سینٹر {pa['area_ur']}",
            "province": "Punjab",
            "city": "Lahore",
            "address": f"{pa['area_en']}, Lahore",
            "is_accessible_venue": "true",
            "booth_count": 2,
            "constituency_code": pa["pa_code"],
        }
        for pa in pa_records
    )
    return rows


def _build_serial_range_rows(pa_records: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for pa in pa_records:
        na_code = str(pa["parent_na_code"])
        pa_code = str(pa["pa_code"])
        block_code = str(pa["block_code"])
        rows.append(
            {
                "polling_station_code": f"PS-AUTO-{na_code.replace('-', '')}",
                "constituency_code": na_code,
                "block_code": block_code,
                "serial_start": 1,
                "serial_end": 100,
            },
        )
        rows.append(
            {
                "polling_station_code": f"PS-AUTO-{pa_code.replace('-', '')}",
                "constituency_code": pa_code,
                "block_code": block_code,
                "serial_start": 1,
                "serial_end": 100,
            },
        )
    return rows


def _build_citizen_rows(pa_records: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    voter_global_idx = 0
    for pa in pa_records:
        block_code = str(pa["block_code"])
        district = str(pa["district"])
        count = int(pa["voter_count"])
        for serial_num in range(1, count + 1):
            voter_global_idx += 1
            mid = 6000000 + voter_global_idx
            tail = (voter_global_idx % 9) + 1
            first_en, first_ur = FIRST_NAMES[(voter_global_idx - 1) % len(FIRST_NAMES)]
            last_en, last_ur = LAST_NAMES[((voter_global_idx - 1) // len(FIRST_NAMES)) % len(LAST_NAMES)]
            rows.append(
                {
                    "cnic": f"35202-{mid:07d}-{tail}",
                    "full_name": f"{first_en} {last_en} #{voter_global_idx:03d}",
                    "full_name_ur": f"{first_ur} {last_ur}",
                    "province": "Punjab",
                    "city": "Lahore",
                    "district": district,
                    "block_code": block_code,
                    "serial_number": serial_num,
                    "is_disabled": "true",
                    "is_deceased": "false",
                    "civil_status": "ACTIVE",
                    "preferred_language": "ur" if voter_global_idx % 4 != 0 else "en",
                },
            )
    if len(rows) != TOTAL_VOTERS:
        raise ValueError(f"Expected {TOTAL_VOTERS} citizen rows, generated {len(rows)}.")
    return rows


def generate_all_csvs(output_dir: Path = OUTPUT_DIR) -> dict[str, int]:
    """Generate all 7 CSV datasets and return row counts per file."""
    pa_records, na_voter_totals = _build_pa_records()

    datasets: list[tuple[str, list[str], list[dict[str, object]]]] = [
        (
            "01_constituencies.csv",
            [
                "code",
                "name",
                "name_ur",
                "assembly_type",
                "parent_na_code",
                "province",
                "district",
                "expected_eligible_voters",
            ],
            _build_constituency_rows(pa_records, na_voter_totals),
        ),
        (
            "02_block_mappings.csv",
            [
                "block_code",
                "province",
                "city",
                "district",
                "area_name",
                "na_constituency_code",
                "pa_constituency_code",
                "na_voter_count",
                "pa_voter_count",
            ],
            [
                {
                    "block_code": pa["block_code"],
                    "province": "Punjab",
                    "city": "Lahore",
                    "district": pa["district"],
                    "area_name": pa["area_en"],
                    "na_constituency_code": pa["parent_na_code"],
                    "pa_constituency_code": pa["pa_code"],
                    "na_voter_count": pa["voter_count"],
                    "pa_voter_count": pa["voter_count"],
                }
                for pa in pa_records
            ],
        ),
        (
            "03_parties.csv",
            ["code", "name", "name_ur", "short_name", "symbol_code", "symbol_name", "symbol_name_ur"],
            [
                {
                    "code": code,
                    "name": name,
                    "name_ur": name_ur,
                    "short_name": short_name,
                    "symbol_code": sym_code,
                    "symbol_name": sym_name,
                    "symbol_name_ur": sym_name_ur,
                }
                for code, name, name_ur, short_name, sym_code, sym_name, sym_name_ur in PARTIES
            ],
        ),
        (
            "04_candidates.csv",
            [
                "constituency_code",
                "full_name",
                "full_name_ur",
                "party_code",
                "symbol_code",
                "symbol_name",
                "symbol_name_ur",
                "ballot_position",
            ],
            _build_candidate_rows(pa_records),
        ),
        (
            "05_polling_stations.csv",
            [
                "code",
                "name",
                "name_ur",
                "province",
                "city",
                "address",
                "is_accessible_venue",
                "booth_count",
                "constituency_code",
            ],
            _build_polling_station_rows(pa_records),
        ),
        (
            "06_serial_ranges.csv",
            ["polling_station_code", "constituency_code", "block_code", "serial_start", "serial_end"],
            _build_serial_range_rows(pa_records),
        ),
        (
            "07_nadra_citizens.csv",
            [
                "cnic",
                "full_name",
                "full_name_ur",
                "province",
                "city",
                "district",
                "block_code",
                "serial_number",
                "is_disabled",
                "is_deceased",
                "civil_status",
                "preferred_language",
            ],
            _build_citizen_rows(pa_records),
        ),
    ]

    counts: dict[str, int] = {}
    for filename, fieldnames, rows in datasets:
        _write_csv(output_dir / filename, fieldnames, rows)
        counts[filename] = len(rows)
    return counts


def main() -> None:
    counts = generate_all_csvs()
    sys.stdout.write(f"Generated complete auto-election CSV dataset in: {OUTPUT_DIR}\n")
    for filename, count in counts.items():
        sys.stdout.write(f"  - {filename}: {count} rows\n")


if __name__ == "__main__":
    main()
