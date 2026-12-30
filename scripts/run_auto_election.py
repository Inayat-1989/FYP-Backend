"""Run a complete, automatic end-to-end election through the real production API flow.

This script does NOT implement a separate or shortcut flow. Every action goes through
the exact same `/api/v1/...` DRF endpoints used by the Admin Portal and Voter Booth:
  1. 3-layer Admin authentication (Password -> Mailpit Email OTP -> PIN)
  2. Create DRAFT election (`POST /api/v1/elections/`)
  3. Upload, validate, and promote all 7 CSV datasets (`POST /api/v1/imports/upload/` + `promote/`)
     - 7 NA constituencies + 31 PA constituencies (38 ballots)
     - 31 balanced block mappings (strict NA == sum(PA) reconciliation)
     - 6 political parties & electoral symbols
     - 152 candidates (4 per constituency across all 38 ballots)
     - 38 accessible polling stations
     - 62 non-overlapping serial ranges
     - 500 eligible disabled NADRA citizens
  4. Verify strict NA-vs-PA reconciliation (`GET /api/v1/elections/<id>/reconciliation/`)
  5. Transition election `DRAFT -> SCHEDULED -> OPEN`
  6. For every participating voter:
     - Enroll biometric credential (`POST /api/v1/voters/biometrics/register/options/` + `verify/`)
     - Authenticate voter (`POST /api/v1/voters/auth/options/` + `verify/`)
     - Fetch per-session randomized NA + PA ballots (`GET /api/v1/voting/ballots/me/`)
     - Update anonymous progress funnel (`PATCH /api/v1/voting/progress/`: DRAFT -> CONFIRMED)
     - Execute real 2048-bit RSA blind-signature protocol (`POST /api/v1/voting/authorizations/`)
     - Unblind signature and cast unauthenticated anonymous ballot (`POST /api/v1/voting/ballots/`)
  7. Verify live turnout & results embargo while OPEN
  8. Transition `OPEN -> CLOSED -> TALLYING`
  9. Compute tallies (`POST /api/v1/results/elections/<id>/compute/`)
 10. Verify 4-Way Conservation Audit & SHA-256 ballot hash chain (`GET /api/v1/results/elections/<id>/conservation/`)
 11. Certify election (`TALLYING -> CERTIFIED`) and print complete 7 NA + 31 PA results.

Usage (inside Docker container — recommended):
  docker exec -e THROTTLE_VOTER_AUTH_RATE=10000/minute evoting-backend \
    python scripts/run_auto_election.py \
    --admin-identifier <SUPER_ADMIN_USERNAME_OR_EMAIL> \
    --admin-password <PASSWORD> \
    --admin-pin <PIN> \
    --close-existing-open
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "auto_election_data"
HTTP_OK = 200
HTTP_CREATED = 201
HTTP_CONFLICT = 409
HTTP_TOO_MANY_REQUESTS = 429
MAX_HTTP_RETRIES = 5
MAX_TURNOUT_PCT = 100.0
PROGRESS_LOG_INTERVAL = 25

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _log(message: str = "") -> None:
    sys.stdout.write(f"{message}\n")
    sys.stdout.flush()


class ApiTransport:
    """Thin transport wrapper supporting both in-process WSGI (DRF APIClient) and live HTTP."""

    def __init__(self, *, mode: str, base_url: str) -> None:
        """Initialize transport in 'wsgi' or 'http' mode."""
        self.mode = mode
        self.base_url = base_url.rstrip("/")
        self._wsgi_client: Any = None
        if mode == "wsgi":
            from rest_framework.test import APIClient  # noqa: PLC0415

            self._wsgi_client = APIClient()

    def _request_wsgi(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        headers: dict[str, str] = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
        fn = getattr(self._wsgi_client, method.lower())
        resp = fn(path, payload, format="json", **headers) if payload is not None else fn(path, **headers)
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": getattr(resp, "content", b"").decode("utf-8", errors="replace")}
        return resp.status_code, data

    def _request_http(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req_headers = {"Accept": "application/json"}
        if body is not None:
            req_headers["Content-Type"] = "application/json"
        if token:
            req_headers["Authorization"] = f"Bearer {token}"

        for attempt in range(MAX_HTTP_RETRIES):
            req = urllib.request.Request(url, data=body, headers=req_headers, method=method.upper())  # noqa: S310
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                    raw = resp.read().decode("utf-8")
                    return resp.status, json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace")
                if exc.code == HTTP_TOO_MANY_REQUESTS and attempt < MAX_HTTP_RETRIES - 1:
                    retry_after = int(exc.headers.get("Retry-After", "5"))
                    _log(f"  [throttle] 429 on {path}; sleeping {retry_after}s...")
                    time.sleep(retry_after)
                    continue
                try:
                    parsed = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    parsed = {"raw": raw}
                return exc.code, parsed
        raise RuntimeError(f"Exhausted retries for {method} {path}")

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if self.mode == "wsgi":
            return self._request_wsgi(method, path, payload=payload, token=token)
        return self._request_http(method, path, payload=payload, token=token)


def _expect_status(
    status_code: int,
    data: dict[str, Any],
    expected: int | tuple[int, ...],
    context: str,
) -> dict[str, Any]:
    allowed = (expected,) if isinstance(expected, int) else expected
    if status_code not in allowed:
        raise RuntimeError(f"{context} failed (HTTP {status_code}): {json.dumps(data, ensure_ascii=False)}")
    return data


def _fetch_latest_otp_from_mailpit(mailpit_url: str, *, after_count: int = 0) -> str:
    """Poll Mailpit's REST API for the latest 6-digit admin login OTP email."""
    base = mailpit_url.rstrip("/")
    for _ in range(20):
        with urllib.request.urlopen(f"{base}/api/v1/messages", timeout=10) as resp:  # noqa: S310
            listing = json.loads(resp.read().decode("utf-8"))
        messages = listing.get("messages") or []
        if len(messages) > after_count and messages:
            latest_id = messages[0]["ID"]
            with urllib.request.urlopen(f"{base}/api/v1/message/{latest_id}", timeout=10) as mresp:  # noqa: S310
                detail = json.loads(mresp.read().decode("utf-8"))
            text = detail.get("Text") or detail.get("HTML") or ""
            match = re.search(r"\b(\d{6})\b", text)
            if match:
                return match.group(1)
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for 6-digit OTP email in Mailpit at {base}.")


def _get_mailpit_message_count(mailpit_url: str) -> int:
    try:
        with urllib.request.urlopen(f"{mailpit_url.rstrip('/')}/api/v1/messages", timeout=5) as resp:  # noqa: S310
            listing = json.loads(resp.read().decode("utf-8"))
        return len(listing.get("messages") or [])
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return 0


def _admin_3_layer_login(
    api: ApiTransport,
    *,
    identifier: str,
    password: str,
    pin: str,
    mailpit_url: str,
) -> tuple[str, dict[str, Any]]:
    before_count = _get_mailpit_message_count(mailpit_url)
    st1, d1 = api.request(
        "POST",
        "/api/v1/accounts/auth/login/password/",
        payload={"identifier": identifier, "password": password},
    )
    _expect_status(st1, d1, HTTP_OK, "Admin step 1 (password)")
    challenge_token = d1["challenge_token"]

    otp_code = _fetch_latest_otp_from_mailpit(mailpit_url, after_count=before_count)

    st2, d2 = api.request(
        "POST",
        "/api/v1/accounts/auth/login/otp/",
        payload={"challenge_token": challenge_token, "otp_code": otp_code},
    )
    _expect_status(st2, d2, HTTP_OK, "Admin step 2 (OTP)")

    st3, d3 = api.request(
        "POST",
        "/api/v1/accounts/auth/login/pin/",
        payload={"challenge_token": challenge_token, "pin": pin},
    )
    _expect_status(st3, d3, HTTP_OK, "Admin step 3 (PIN)")
    return d3["access_token"], d3


def _upload_and_promote(
    api: ApiTransport,
    *,
    admin_token: str,
    import_type: str,
    csv_path: Path,
    election_id: str | None = None,
) -> dict[str, Any]:
    if not csv_path.exists():
        raise FileNotFoundError(
            f"Missing CSV file: {csv_path}. Run `python scripts/generate_auto_election_csvs.py` first.",
        )
    payload: dict[str, Any] = {
        "import_type": import_type,
        "filename": csv_path.name,
        "csv_content": csv_path.read_text(encoding="utf-8"),
        "notes": f"Automatic complete election import ({import_type})",
    }
    if election_id:
        payload["election"] = election_id

    st_up, rec = api.request("POST", "/api/v1/imports/upload/", payload=payload, token=admin_token)
    _expect_status(st_up, rec, HTTP_CREATED, f"CSV upload {import_type} ({csv_path.name})")
    if rec.get("status") != "VALIDATED" or rec.get("error_rows", 0) != 0:
        raise RuntimeError(
            f"CSV validation failed for {csv_path.name}: "
            f"status={rec.get('status')}, error_rows={rec.get('error_rows')}, "
            f"errors={rec.get('row_errors', [])[:5]}",
        )

    st_pr, prom = api.request("POST", f"/api/v1/imports/{rec['id']}/promote/", token=admin_token)
    _expect_status(st_pr, prom, HTTP_OK, f"CSV promote {import_type} ({csv_path.name})")
    _log(
        f"  [csv] {import_type:<17} -> {csv_path.name:<24} "
        f"validated={prom.get('valid_rows')} promoted={prom.get('promoted_rows')}",
    )
    return prom


def _upload_all_seven_csvs(api: ApiTransport, *, admin_token: str, data_dir: Path, election_id: str) -> None:
    imports_plan: list[tuple[str, str, str | None]] = [
        ("CONSTITUENCIES", "01_constituencies.csv", election_id),
        ("BLOCK_MAPPINGS", "02_block_mappings.csv", election_id),
        ("PARTIES", "03_parties.csv", None),
        ("CANDIDATES", "04_candidates.csv", election_id),
        ("POLLING_STATIONS", "05_polling_stations.csv", election_id),
        ("SERIAL_RANGES", "06_serial_ranges.csv", election_id),
        ("NADRA_CITIZENS", "07_nadra_citizens.csv", None),
    ]
    for import_type, filename, bound_election_id in imports_plan:
        _upload_and_promote(
            api,
            admin_token=admin_token,
            import_type=import_type,
            csv_path=data_dir / filename,
            election_id=bound_election_id,
        )


def _load_csv_citizens(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _fetch_citizen_id_map(api: ApiTransport, *, admin_token: str) -> dict[str, str]:
    """Fetch all citizens via paginated API and map full_name -> citizen UUID."""
    by_name: dict[str, str] = {}
    page = 1
    while True:
        st, data = api.request(
            "GET",
            f"/api/v1/voters/citizens/?page={page}&page_size=100",
            token=admin_token,
        )
        _expect_status(st, data, HTTP_OK, f"List NADRA citizens page {page}")
        for item in data.get("results", []):
            by_name[item["full_name"]] = item["id"]
        if not data.get("next"):
            break
        page += 1
    return by_name


def _enroll_and_cast_voter(
    api: ApiTransport,
    *,
    admin_token: str,
    citizen_id: str,
    cnic: str,
    cred_id: str,
    rng: random.Random,
    blind_token_fn: Any,
    generate_token_fn: Any,
    unblind_sig_fn: Any,
) -> tuple[str, str]:
    """Run one voter through real biometric enrollment, login, RSA blind-signing, and anonymous casting."""
    pub_key_sim = f"pub-{cred_id}"

    st_ro, reg_opts = api.request(
        "POST",
        "/api/v1/voters/biometrics/register/options/",
        payload={"citizen": citizen_id},
        token=admin_token,
    )
    _expect_status(st_ro, reg_opts, HTTP_OK, f"Biometric register options ({cred_id})")
    st_rv, reg_ver = api.request(
        "POST",
        "/api/v1/voters/biometrics/register/verify/",
        payload={
            "challenge_token": reg_opts["challenge_token"],
            "biometric_provider": "SIMULATED",
            "device_label": "Auto-Election Demo Sensor",
            "credential": {
                "credential_id": cred_id,
                "challenge": reg_opts["challenge"],
                "public_key": pub_key_sim,
                "sign_count": 1,
            },
        },
        token=admin_token,
    )
    if st_rv not in (HTTP_CREATED, HTTP_CONFLICT):
        _expect_status(st_rv, reg_ver, HTTP_CREATED, f"Biometric register verify ({cred_id})")

    st_ao, auth_opts = api.request(
        "POST",
        "/api/v1/voters/auth/options/",
        payload={"auth_method": "CNIC_FIRST", "cnic": cnic},
    )
    _expect_status(st_ao, auth_opts, HTTP_OK, f"Voter auth options ({cnic})")

    challenge_b64 = auth_opts["challenge"]
    sig_token = base64.urlsafe_b64encode(f"{pub_key_sim}:{challenge_b64}".encode()).decode("utf-8")
    st_av, auth_ver = api.request(
        "POST",
        "/api/v1/voters/auth/verify/",
        payload={
            "challenge_token": auth_opts["challenge_token"],
            "biometric_provider": "SIMULATED",
            "credential": {
                "credential_id": cred_id,
                "challenge": challenge_b64,
                "simulated_signature": sig_token,
                "sign_count": 2,
            },
        },
    )
    _expect_status(st_av, auth_ver, HTTP_OK, f"Voter auth verify ({cnic})")
    voter_token = auth_ver["access_token"]

    st_bm, overview = api.request("GET", "/api/v1/voting/ballots/me/", token=voter_token)
    _expect_status(st_bm, overview, HTTP_OK, f"Fetch ballots ({cnic})")

    chosen_codes: list[str] = []
    for assembly_type, ballot_key in (("NATIONAL", "national_ballot"), ("PROVINCIAL", "provincial_ballot")):
        ballot = overview[ballot_key]
        candidates = ballot["candidates"]
        weights = [0.40, 0.30, 0.20, 0.10][: len(candidates)]
        if len(weights) < len(candidates):
            weights.extend([0.10] * (len(candidates) - len(weights)))
        chosen = rng.choices(candidates, weights=weights, k=1)[0]
        chosen_codes.append(ballot["constituency_code"])

        for stage in ("DRAFT", "CONFIRMED"):
            st_p, d_p = api.request(
                "PATCH",
                "/api/v1/voting/progress/",
                payload={"assembly_type": assembly_type, "stage": stage},
                token=voter_token,
            )
            _expect_status(st_p, d_p, HTTP_OK, f"Progress {assembly_type} {stage}")

        pub_key = ballot["signing_public_key"]
        raw_tok = generate_token_fn()
        blinded_hex, r_hex = blind_token_fn(
            token_hex=raw_tok,
            n_hex=pub_key["public_modulus_hex"],
            e=pub_key["public_exponent"],
        )
        st_az, az = api.request(
            "POST",
            "/api/v1/voting/authorizations/",
            payload={"assembly_type": assembly_type, "blinded_token_hex": blinded_hex},
            token=voter_token,
        )
        _expect_status(st_az, az, HTTP_OK, f"RSA blind authorization ({assembly_type})")

        unblinded_sig = unblind_sig_fn(
            blinded_sig_hex=az["blinded_signature_hex"],
            r_hex=r_hex,
            n_hex=pub_key["public_modulus_hex"],
        )

        st_cast, cast_d = api.request(
            "POST",
            "/api/v1/voting/ballots/",
            payload={
                "election_constituency": ballot["election_constituency_id"],
                "election_candidate": chosen["id"],
                "token_hex": raw_tok,
                "unblinded_signature_hex": unblinded_sig,
            },
            token=None,
        )
        _expect_status(st_cast, cast_d, HTTP_CREATED, f"Anonymous cast ({assembly_type})")

    return chosen_codes[0], chosen_codes[1]


def _handle_existing_open_election(
    api: ApiTransport,
    *,
    admin_token: str,
    close_existing_open: bool,
    new_election_code: str,
) -> None:
    st_open, open_list = api.request("GET", "/api/v1/elections/?status=OPEN", token=admin_token)
    _expect_status(st_open, open_list, HTTP_OK, "Check existing OPEN election")
    existing_open = open_list.get("results") or []
    if not existing_open:
        return
    conflict = existing_open[0]
    if not close_existing_open:
        raise SystemExit(
            f"Blocked: Election '{conflict['code']}' is currently OPEN (single-OPEN DB constraint). "
            "Re-run with --close-existing-open to close it via the real transition API first.",
        )
    _log(f"  Closing existing OPEN election '{conflict['code']}' via transition API...")
    st_cl, d_cl = api.request(
        "POST",
        f"/api/v1/elections/{conflict['id']}/transition/",
        payload={
            "target_status": "CLOSED",
            "reason": f"Closed before opening automatic election {new_election_code}.",
        },
        token=admin_token,
    )
    _expect_status(st_cl, d_cl, HTTP_OK, f"Close existing OPEN election {conflict['code']}")


def _transition_sequence(
    api: ApiTransport,
    *,
    admin_token: str,
    election_id: str,
    targets: tuple[str, ...],
) -> dict[str, Any]:
    last_resp: dict[str, Any] = {}
    for target in targets:
        st_tr, d_tr = api.request(
            "POST",
            f"/api/v1/elections/{election_id}/transition/",
            payload={"target_status": target, "reason": f"Auto-election transition to {target}"},
            token=admin_token,
        )
        _expect_status(st_tr, d_tr, HTTP_OK, f"Transition to {target}")
        _log(f"  Election status -> {d_tr['status']}")
        last_resp = d_tr
    return last_resp


def _print_certified_summary(
    *,
    certified: dict[str, Any],
    computed: dict[str, Any],
    conservation: dict[str, Any],
    participating_count: int,
    total_citizens: int,
    elapsed_seconds: float,
) -> None:
    _log("\n[9/9] CERTIFIED ELECTION RESULTS SUMMARY")
    _log("=" * 78)
    constituencies = computed.get("constituencies", [])
    na_results = [c for c in constituencies if c.get("assembly_type") == "NATIONAL"]
    pa_results = [c for c in constituencies if c.get("assembly_type") == "PROVINCIAL"]

    _log(f"\nNATIONAL ASSEMBLY ({len(na_results)} ballots):")
    for c in sorted(na_results, key=lambda x: x["constituency_code"]):
        tie_tag = " [TIE]" if c.get("is_tie") else ""
        _log(
            f"  {c['constituency_code']:<8} | Ballots: {c['total_anonymous_ballots']:>3} "
            f"| Winner: {c.get('winner_candidate_name') or 'N/A'}{tie_tag}",
        )

    _log(f"\nPROVINCIAL ASSEMBLY ({len(pa_results)} ballots):")
    for c in sorted(pa_results, key=lambda x: x["constituency_code"]):
        tie_tag = " [TIE]" if c.get("is_tie") else ""
        _log(
            f"  {c['constituency_code']:<8} | Ballots: {c['total_anonymous_ballots']:>3} "
            f"| Winner: {c.get('winner_candidate_name') or 'N/A'}{tie_tag}",
        )

    _log("\n" + "=" * 78)
    _log(f"Election Code        : {certified['code']} ({certified['status']})")
    _log(f"Constituencies       : {len(na_results)} NA + {len(pa_results)} PA = {len(constituencies)} total")
    _log(f"Participating Voters : {participating_count} / {total_citizens}")
    _log(f"Anonymous Ballots    : {participating_count * 2} (RSA-2048 blind-signed)")
    _log(f"All Reconciled       : {computed.get('all_constituencies_reconciled')}")
    _log(f"4-Way Conservation   : {conservation.get('all_checks_passed')}")
    _log(f"Hash Chain Verified  : {conservation.get('hash_chain', {}).get('is_valid')}")
    _log(f"Total Runtime        : {elapsed_seconds:.1f}s")
    _log("=" * 78)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a complete automatic election (7 NA, 31 PA, 500 voters) via the real production API.",
    )
    parser.add_argument(
        "--mode",
        choices=("wsgi", "http"),
        default="wsgi",
        help="API transport mode: 'wsgi' (default, in-process DRF APIClient) or 'http' (live server URL).",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Backend URL for --mode http.")
    parser.add_argument(
        "--mailpit-url",
        default=os.environ.get("MAILPIT_API_URL", "http://mailpit:8025"),
        help="Mailpit HTTP API base URL for reading the real 3-layer admin login OTP.",
    )
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Directory containing the 7 CSV files.")
    parser.add_argument("--election-code", default="AUTO-GE-2026-01", help="Unique election code to create.")
    parser.add_argument(
        "--election-title",
        default="Automatic General Election 2026 (7 NA · 31 PA · 500 Voters)",
        help="Election title.",
    )
    parser.add_argument(
        "--admin-identifier",
        default=os.environ.get("AUTO_ELECTION_ADMIN_IDENTIFIER", ""),
        help="SUPER_ADMIN username or email for 3-layer authentication.",
    )
    parser.add_argument(
        "--admin-password",
        default=os.environ.get("AUTO_ELECTION_ADMIN_PASSWORD", ""),
        help="SUPER_ADMIN password.",
    )
    parser.add_argument(
        "--admin-pin",
        default=os.environ.get("AUTO_ELECTION_ADMIN_PIN", ""),
        help="SUPER_ADMIN PIN.",
    )
    parser.add_argument(
        "--turnout-pct",
        type=float,
        default=MAX_TURNOUT_PCT,
        help="Percentage of the 500 eligible voters who cast ballots (default: 100.0).",
    )
    parser.add_argument("--seed", type=int, default=2026, help="Deterministic random seed for ballot choices.")
    parser.add_argument(
        "--close-existing-open",
        action="store_true",
        help="Close any currently OPEN election (via real transition API) before opening this one.",
    )
    return parser.parse_args()


def _cast_all_voters(
    api: ApiTransport,
    *,
    admin_token: str,
    election_code: str,
    citizens_csv: list[dict[str, str]],
    turnout_pct: float,
    seed: int,
) -> int:
    from blind_crypto.services import (  # noqa: PLC0415
        blind_token,
        generate_random_ballot_token,
        unblind_signature,
    )

    rng = random.Random(seed)  # noqa: S311
    target_voters = max(1, round(len(citizens_csv) * (turnout_pct / MAX_TURNOUT_PCT)))
    participating = citizens_csv[:target_voters]

    _log(
        f"\n[6/9] Casting real RSA blind-signed NA + PA ballots for "
        f"{len(participating)}/{len(citizens_csv)} voters...",
    )
    citizen_id_map = _fetch_citizen_id_map(api, admin_token=admin_token)
    cast_started = time.perf_counter()

    for idx, row in enumerate(participating, start=1):
        full_name = row["full_name"].strip()
        cnic = row["cnic"].strip()
        citizen_id = citizen_id_map.get(full_name)
        if not citizen_id:
            raise RuntimeError(f"Promoted citizen '{full_name}' not found via /api/v1/voters/citizens/.")
        _enroll_and_cast_voter(
            api,
            admin_token=admin_token,
            citizen_id=citizen_id,
            cnic=cnic,
            cred_id=f"cred-auto-{election_code.lower()}-{idx:04d}",
            rng=rng,
            blind_token_fn=blind_token,
            generate_token_fn=generate_random_ballot_token,
            unblind_sig_fn=unblind_signature,
        )
        if idx % PROGRESS_LOG_INTERVAL == 0 or idx == len(participating):
            elapsed = time.perf_counter() - cast_started
            _log(f"  [{idx:>3}/{len(participating)}] Cast {idx * 2:>4} anonymous RSA ballots ({elapsed:.1f}s)")
    return len(participating)


def _close_tally_and_certify(
    api: ApiTransport,
    *,
    admin_token: str,
    election_id: str,
    participating_count: int,
    total_citizens: int,
    t_start: float,
) -> None:
    _log("\n[7/9] Verifying live turnout & strict results embargo while OPEN...")
    st_to, turnout = api.request("GET", f"/api/v1/results/turnout/?election={election_id}", token=admin_token)
    _expect_status(st_to, turnout, HTTP_OK, "Live turnout")
    st_emb, _ = api.request("GET", f"/api/v1/results/elections/{election_id}/", token=admin_token)
    if st_emb != HTTP_CONFLICT:
        raise RuntimeError(f"Expected 409 RESULTS_EMBARGOED_WHILE_OPEN while OPEN, got HTTP {st_emb}.")
    _log(
        f"  Turnout: NA cast={turnout['participation_funnel']['na']['cast']}, "
        f"PA cast={turnout['participation_funnel']['pa']['cast']} | Embargo verified (HTTP 409).",
    )

    _log("\n[8/9] Closing election, computing tallies, verifying 4-Way Conservation, and certifying...")
    _transition_sequence(api, admin_token=admin_token, election_id=election_id, targets=("CLOSED", "TALLYING"))

    st_comp, computed = api.request("POST", f"/api/v1/results/elections/{election_id}/compute/", token=admin_token)
    _expect_status(st_comp, computed, HTTP_OK, "Compute election results")

    st_cons, conservation = api.request(
        "GET",
        f"/api/v1/results/elections/{election_id}/conservation/",
        token=admin_token,
    )
    _expect_status(st_cons, conservation, HTTP_OK, "4-Way Conservation Audit")
    if not conservation.get("all_checks_passed"):
        raise RuntimeError(f"4-Way Conservation Audit failed: {json.dumps(conservation, indent=2)}")

    certified = _transition_sequence(api, admin_token=admin_token, election_id=election_id, targets=("CERTIFIED",))
    _print_certified_summary(
        certified=certified,
        computed=computed,
        conservation=conservation,
        participating_count=participating_count,
        total_citizens=total_citizens,
        elapsed_seconds=time.perf_counter() - t_start,
    )


def main() -> None:
    args = parse_args()
    if not (args.admin_identifier and args.admin_password and args.admin_pin):
        raise SystemExit(
            "Error: Provide --admin-identifier, --admin-password, and --admin-pin "
            "(or set AUTO_ELECTION_ADMIN_IDENTIFIER/PASSWORD/PIN) for a SUPER_ADMIN account.",
        )
    if not (0 < args.turnout_pct <= MAX_TURNOUT_PCT):
        raise SystemExit("Error: --turnout-pct must be in (0, 100].")

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    import django  # noqa: PLC0415

    django.setup()
    from django.utils import timezone  # noqa: PLC0415

    api = ApiTransport(mode=args.mode, base_url=args.base_url)
    t_start = time.perf_counter()

    _log("=" * 78)
    _log(f"AUTOMATIC COMPLETE ELECTION RUNNER ({args.election_code})")
    _log(f"Mode: {args.mode} | Data dir: {args.data_dir} | Turnout target: {args.turnout_pct:.1f}%")
    _log("=" * 78)

    _log("\n[1/9] Authenticating SUPER_ADMIN via 3-layer auth (Password -> Mailpit OTP -> PIN)...")
    admin_token, login_data = _admin_3_layer_login(
        api,
        identifier=args.admin_identifier,
        password=args.admin_password,
        pin=args.admin_pin,
        mailpit_url=args.mailpit_url,
    )
    role = login_data.get("user", {}).get("role")
    if role != "SUPER_ADMIN":
        raise SystemExit(
            f"Error: Logged-in account has role '{role}', but SUPER_ADMIN is required for "
            "direct Maker-Checker election transitions.",
        )
    _log(f"  Authenticated as {login_data['user']['username']} ({role}).")

    _handle_existing_open_election(
        api,
        admin_token=admin_token,
        close_existing_open=args.close_existing_open,
        new_election_code=args.election_code,
    )

    _log("\n[2/9] Creating or resuming DRAFT election...")
    st_find, found_list = api.request(
        "GET",
        f"/api/v1/elections/?search={args.election_code}",
        token=admin_token,
    )
    _expect_status(st_find, found_list, HTTP_OK, "Lookup existing election")
    existing_draft = next(
        (e for e in (found_list.get("results") or []) if e["code"] == args.election_code and e["status"] == "DRAFT"),
        None,
    )
    if existing_draft is not None:
        election = existing_draft
        election_id = election["id"]
        _log(f"  Resuming existing DRAFT election {election['code']} (id={election_id}).")
    else:
        now = timezone.now()
        st_el, election = api.request(
            "POST",
            "/api/v1/elections/",
            payload={
                "code": args.election_code,
                "title": args.election_title,
                "title_ur": "خودکار عام انتخابات 2026 (7 قومی · 31 صوبائی · 500 ووٹرز)",
                "scheduled_start_at": (now + timedelta(minutes=1)).isoformat(),
                "scheduled_end_at": (now + timedelta(hours=8)).isoformat(),
                "timezone_name": "Asia/Karachi",
            },
            token=admin_token,
        )
        _expect_status(st_el, election, HTTP_CREATED, "Create DRAFT election")
        election_id = election["id"]
        _log(f"  Created election {election['code']} (id={election_id}).")

    _log("\n[3/9] Uploading, validating, and promoting all 7 CSV datasets...")
    _upload_all_seven_csvs(api, admin_token=admin_token, data_dir=args.data_dir, election_id=election_id)

    _log("\n[4/9] Verifying strict NA-vs-PA reconciliation...")
    st_rec, recon = api.request("GET", f"/api/v1/elections/{election_id}/reconciliation/", token=admin_token)
    _expect_status(st_rec, recon, HTTP_OK, "Election reconciliation check")
    if not recon.get("is_reconciled"):
        raise RuntimeError(f"Reconciliation failed: {recon.get('discrepancies')}")
    _log(f"  Reconciliation PASSED (is_reconciled=True, discrepancies={len(recon.get('discrepancies', []))}).")

    _log("\n[5/9] Transitioning election DRAFT -> SCHEDULED -> OPEN...")
    _transition_sequence(api, admin_token=admin_token, election_id=election_id, targets=("SCHEDULED", "OPEN"))

    citizens_csv = _load_csv_citizens(args.data_dir / "07_nadra_citizens.csv")
    participating_count = _cast_all_voters(
        api,
        admin_token=admin_token,
        election_code=args.election_code,
        citizens_csv=citizens_csv,
        turnout_pct=args.turnout_pct,
        seed=args.seed,
    )
    _close_tally_and_certify(
        api,
        admin_token=admin_token,
        election_id=election_id,
        participating_count=participating_count,
        total_citizens=len(citizens_csv),
        t_start=t_start,
    )


if __name__ == "__main__":
    main()
