# FYP-Backend — Accessible E-Voting REST API

Modular monolith REST API built with **Python 3.13 + Django 6.1 + Django REST Framework + PostgreSQL 16 + Redis + Celery + Mailpit** for the **E-Voting System for Visually Impaired Voters**.

> **Backend Rules & Standards**: Read [BACKEND_STANDARDS_AND_RULES.md](BACKEND_STANDARDS_AND_RULES.md) before adding models, services, endpoints, or migrations.

---

## Implemented Apps & Endpoints (`/api/v1/`)

- **`core/`** — `AuditTrackedModel`, `NonDeletableModel`, `ImmutableModel`, `StandardResultsSetPagination` (max `page_size=100`), `FallbackJSONContentNegotiation`, `RequestIDMiddleware`, `execute_with_retry`, custom exceptions & uniform JSON error handlers, `/api/v1/health/`, `/`, `/api/v1/`.
- **`audit/`** — Append-only immutable `AuditEvent` (blocks single & bulk `.update()`/`.delete()`) and read-only `/api/v1/audit/events/`.
- **`accounts/`** — 3-Layer Admin Auth (**Password → Mailpit/SMTP Email OTP → PIN**), revocable `AdminSession` (`Bearer` + `HttpOnly` cookie), 4-tier RBAC (`CREATOR_SUPERUSER`, `SUPER_ADMIN`, `ELECTION_MANAGER`, `VIEWER`), `/api/v1/accounts/auth/*`, `/api/v1/accounts/admins/*`, `/api/v1/accounts/dashboard/summary/`, and `bootstrap_admin` CLI.
- **`elections/`** — `Election` lifecycle state machine (`DRAFT → SCHEDULED → OPEN → SUSPENDED/CLOSED → TALLYING → CERTIFIED/CANCELLED`), freeze lock after `DRAFT`, configurable `MIN_ELECTION_LEAD_HOURS`, PostgreSQL partial-unique single-`OPEN` constraint, **strict blocking NA-vs-PA reconciliation gate**, immutable `ElectionEvent`, and `/api/v1/elections/*`.
- **`constituencies/`** — NA/PA `Constituency` hierarchy, `BlockCode`, `ElectionConstituency`, `ElectionBlockMapping` under `/api/v1/constituencies/*`.
- **`candidates/`** — `PoliticalParty`, `ElectoralSymbol`, `Candidate`, and `ElectionCandidate` with auto-generated bilingual English + Urdu TTS & confirmation prompts under `/api/v1/candidates/*`.
- **`polling/`** — `PollingStation`, `ElectionPollingStation`, `PollingStationConstituency`, and atomic non-overlapping `PollingStationSerialRange` under `/api/v1/polling/*`.
- *Upcoming*: `voters/` (Sprint 4 — `NadraCitizen`, per-election `Voter`, WebAuthn), `imports/` (Sprint 5 — CSV retention), `cryptography/` + `ballots/` + `voting/` + `results/` (Sprint 6 — RSA blind signatures), and `ai_assistant/` (`ADR-021`).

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
