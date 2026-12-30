# FYP-Backend — Accessible E-Voting REST API

Modular monolith REST API built with **Python 3.13 + Django 6.1 + Django REST Framework + PostgreSQL 16 + Redis + Celery + Mailpit** for the **E-Voting System for Visually Impaired Voters**.

> **Backend Rules & Standards**: Read [BACKEND_STANDARDS_AND_RULES.md](BACKEND_STANDARDS_AND_RULES.md) before adding models, services, endpoints, or migrations.

---

## Implemented Apps & Endpoints (`/api/v1/`)

- **`core/`** — `AuditTrackedModel`, `NonDeletableModel`, `ImmutableModel`, `SoftDeletableAuditModel`, `StandardResultsSetPagination` (max `page_size=100`), `FallbackJSONContentNegotiation`, `RequestIDMiddleware`, `NamedScopeRateThrottle`, `execute_with_retry`, custom exceptions with mandatory bilingual `accessible_message_en`/`ur` & uniform JSON error handlers, `/api/v1/health/`, `/`, `/api/v1/`.
- **`audit/`** — Append-only immutable `AuditEvent` (ORM + PostgreSQL 16 `BEFORE UPDATE OR DELETE` trigger) and read-only `/api/v1/audit/events/`.
- **`accounts/`** — 3-Layer Admin Auth (**Password → Mailpit/SMTP Email OTP → PIN**), revocable `AdminSession` (`15m` access + `8h` refresh rotation via `POST /api/v1/accounts/auth/refresh/`, `Bearer` + `HttpOnly` cookie), 4-tier RBAC (`CREATOR_SUPERUSER`, `SUPER_ADMIN`, `ELECTION_MANAGER`, `VIEWER`), `/api/v1/accounts/auth/*`, `/api/v1/accounts/admins/*`, `/api/v1/accounts/dashboard/summary/`, and `bootstrap_admin` CLI.
- **`elections/`** — `Election` 8-state lifecycle (`DRAFT → SCHEDULED → OPEN → SUSPENDED/CLOSED → TALLYING → CERTIFIED/CANCELLED`), freeze lock after `DRAFT`, configurable `MIN_ELECTION_LEAD_HOURS`, PostgreSQL partial-unique single-`OPEN` constraint, **strict blocking NA-vs-PA reconciliation gate**, approval-sealed `EligibleVoterSnapshot`, immutable `ElectionEvent`, and `/api/v1/elections/*`.
- **`constituencies/`** — NA/PA `Constituency` hierarchy, `BlockCode`, `ElectionConstituency`, `ElectionBlockMapping` under `/api/v1/constituencies/*`.
- **`candidates/`** — `PoliticalParty`, `ElectoralSymbol` (multipart PNG/JPEG/SVG party flag & symbol uploads), `Candidate`, and `ElectionCandidate` with bilingual English + Urdu TTS & confirmation prompts under `/api/v1/candidates/*`.
- **`polling/`** — `PollingStation`, `ElectionPollingStation`, `PollingStationConstituency`, and atomic non-overlapping `PollingStationSerialRange` under `/api/v1/polling/*`.
- **`voters/`** — `NadraCitizen` (Fernet-encrypted + HMAC-SHA256 partial-unique CNIC), `BlockSerialAssignment` (composite partial-unique `(block_code, serial_number)`), `BiometricCredential` (platform-locked WebAuthn with `revoked_by`/`revocation_reason`), `WebAuthnChallenge`, election-scoped `Voter`, `VoterPollingAssignment`, strict single-voice neural TTS (`ur-PK-UzmaNeural`/`en-GB-SoniaNeural`, `v3:` disk cache, `15s` timeout, `3` retries, `240/min` throttle) + `prewarm_tts_cache` (`125` clips), under `/api/v1/voters/*`.
- **`imports/`** — Two-step CSV staging/validation/promotion across all 7 NADRA & ECP dataset types, formula-injection guard, mid-election sealed-block guard (`409 ELECTION_SEALED_BLOCK_FROZEN`), private local retention (`PRIVATE_IMPORTS_ROOT` + SHA-256 + `SUPER_ADMIN+` audited `/download/`), and Celery async option under `/api/v1/imports/*`.
- **`governance/`** — `ADR-024` 8-type Maker-Checker 4-Eyes `ChangeApprovalRequest` queue (`SUPER_ADMIN`-only approvals, zero self-approval, `CREATOR_SUPERUSER` excluded, strict field allowlists, `202 Accepted` staging for `ELECTION_MANAGER`) under `/api/v1/governance/*`.
- **`blind_crypto/`** — Per-`(Election, ElectionConstituency)` 2048-bit RSA `ConstituencySigningKey` (Fernet-encrypted private exponent `d`), blind/sign/unblind/verify services.
- **`voting/`** — `VoterSession` (`10m` default timeout + `TimedVoterSessionMiddleware` + per-session `ballot_shuffle_seed`), `BallotStyle`, `VotingParticipation`, immutable `BallotIssuance`, and zero-voter-FK `AnonymousBallot` (SHA-256 hash chain, minute-bucketed `cast_at`, PostgreSQL 16 immutability trigger) under `/api/v1/voting/*`.
- **`results/`** — `CandidateTally`, `ConstituencyResult`, live turnout-only `/api/v1/results/turnout/`, strict `409 RESULTS_EMBARGOED_WHILE_OPEN` on tallies until closed, and 4-Way Conservation Audit & certification gate (`GET /api/v1/results/elections/<id>/conservation/`).
- **`ai_assistant/`** — Stateless bilingual AI subsystem: `POST /api/v1/ai/route/` (`source: "voice_command" | "chat_drawer"`, Layer-1 `<5 ms` EN/UR/Roman-UR fast-path, Layer-2 curated rules + partisan guard, Layer-3 `gemini-3.5-flash-lite` primary + local Ollama `qwen2.5:1.5b` failover, `screen_policies.json` Policy Firewall), `POST /api/v1/ai/interpret/`, `POST /api/v1/ai/assistant/`, optional `POST /api/v1/ai/stt/`, and `GET /api/v1/ai/health/` with zero ballot transcript persistence.

> **Verification Status (2026-12-27)**: `ruff check .` (0 errors), `makemigrations --check --dry-run` (0 drift), `spectacular --fail-on-warn` (0 warnings), and **`pytest` 92/92 passing** across 20 active test files (24 test modules) on live PostgreSQL 16.

---

## Running & Verifying

### Inside Docker Compose (Recommended)
From the repository root (`E-Voting-System-For-Visually-Impaired/`):
```bash
docker compose up -d --build
```
- **API Root**: http://localhost:8000/
- **Swagger OpenAPI Docs**: http://localhost:8000/api/docs/
- **Health Probe**: http://localhost:8000/api/v1/health/
- **Mailpit Local OTP Inbox**: http://localhost:8025

### Bootstrap a Demo Creator Superuser
```bash
docker exec evoting-backend python manage.py bootstrap_admin \
  --username demo_creator \
  --email creator@evoting.local \
  --otp-email creator-otp@evoting.local \
  --password DemoCreatorPass123! \
  --pin 123456 \
  --role CREATOR_SUPERUSER
```

### Quality, Schema & Multi-Layer Test Suite (PostgreSQL 16)
```bash
docker exec evoting-backend ruff check .
docker exec evoting-backend python manage.py makemigrations --check --dry-run
docker exec evoting-backend python manage.py spectacular --file /dev/null --fail-on-warn
docker exec -e DJANGO_SETTINGS_MODULE=config.settings.testing evoting-backend pytest
```
Target individual test pyramid layers with `-m unit`, `-m integration`, `-m security`, or `-m regression`.
