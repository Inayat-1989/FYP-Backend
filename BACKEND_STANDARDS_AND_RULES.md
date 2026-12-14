# Backend Standards, Context & Binding Rules (`FYP-Backend`)

> **MANDATORY READ BEFORE ANY BACKEND EDIT.**
> This is the binding engineering, security, API, biometric, and TTS contract for `E-Voting-System-For-Visually-Impaired/backend/` (Django 6.1 + DRF 3.18 + PostgreSQL 16 + Redis + Celery).
> Complements project-wide invariants in `../AGENTS.md`, `../frontend/FRONTEND_STANDARDS_AND_RULES.md`, and `../docs/PRODUCTION_ENGINEERING_STANDARDS.md` (`ADR-023`).

---

## 1. Layered App Architecture (`ADR-023`)

Every domain app (`accounts`, `audit`, `elections`, `constituencies`, `candidates`, `polling`, `voters`, `voting`, `blind_crypto`, `imports`, `ai_assistant`) MUST follow strict separation of concerns:

| Layer | File | Responsibility |
|---|---|---|
| Models | `models.py` | Schema, constraints, indexes, non-deletable/immutable managers — zero HTTP/request logic. |
| Selectors | `selectors.py` | Read-only queries, `select_related`/`prefetch_related`, PostgreSQL `Count`/`Sum` aggregations. |
| Services | `services.py` | All state mutations inside `transaction.atomic()` + `select_for_update(of=("self",))` + `AuditEvent` recording. |
| Serializers | `serializers.py` | Input/output schemas & field validation only (never embed business transitions or external calls). |
| Views | `views.py` | Thin DRF `APIView` / `ModelViewSet` controllers delegating to `selectors` & `services`, annotated with `@extend_schema`. |
| URLs | `urls.py` | Always use `SimpleRouter` (NEVER `DefaultRouter`) + `UUID_LOOKUP_REGEX` on UUID routes. |
| Permissions | `permissions.py` | 4-tier RBAC (`CREATOR_SUPERUSER`, `SUPER_ADMIN`, `ELECTION_MANAGER`, `VIEWER`) & `BlockDeletePermission`. |

> **Atomic Rollback Guardrail**: Never raise `DomainError` inside `with transaction.atomic():` when you also need failed security counters (`otp_attempts`, `pin_attempts`, lockouts) or `AuditEvent` logs persisted. Capture `error: DomainError | None`, exit the atomic block so telemetry commits, then `if error is not None: raise error`.

---

## 2. Strict JSON-Only API & Bilingual Voter Error Contract

1. **Zero HTML Error Pages (Even in `DEBUG=True`)**:
   - `DEFAULT_RENDERER_CLASSES = ["rest_framework.renderers.JSONRenderer"]` + `FallbackJSONContentNegotiation` (never return `406 Not Acceptable` on `Accept: text/html`).
   - `JSONErrorResponseMiddleware` (`core/middleware.py`) + global catch-all `ApiNotFoundView` (with smart `301` trailing-slash redirect) + `handler400`/`403`/`404`/`500` guarantee that `/health`, `/api/health`, unknown URLs, and malformed UUIDs ALWAYS return structured `application/json` envelopes:
     ```json
     {
       "error": {
         "code": "MACHINE_READABLE_CODE",
         "message": "Developer/operator detail",
         "accessible_message": "Plain English user message",
         "details": {
           "accessible_message_en": "Plain English user message",
           "accessible_message_ur": "واضح اردو پیغام"
         },
         "request_id": "uuid-correlation-id"
       }
     }
     ```
2. **Mandatory Bilingual Voter Errors**:
   - Every voter-facing `DomainError` / `VoterIneligibleError` / `AuthenticationError` / `PreconditionFailedError` / `BiometricVerificationError` MUST include BOTH `details["accessible_message_en"]` and `details["accessible_message_ur"]` so the frontend Zero-Silence Queue TTS Engine immediately speaks the exact reason in Urdu or English.
3. **Pagination & Analytics**:
   - Global `StandardResultsSetPagination` (`page_size` default 25, hard cap 100) + `DjangoFilterBackend`, `SearchFilter`, `OrderingFilter`.
   - Never return unbounded lists for Admin dashboards — expose dedicated server-aggregated `*/summary/` endpoints.

---

## 3. Biometrics, Citizen Eligibility & Native Bilingual TTS

1. **Platform-Locked WebAuthn (`voters/biometrics.py`, `ADR-011`)**:
   - Registration (`build_webauthn_registration_options`) MUST set `AuthenticatorAttachment.PLATFORM`, `ResidentKeyRequirement.REQUIRED`, `UserVerificationRequirement.REQUIRED`, `transports=[AuthenticatorTransport.INTERNAL]`, and `hints=["client-device"]`.
   - Authentication (`build_webauthn_authentication_options`) MUST set `transports=[AuthenticatorTransport.INTERNAL]` and `hints=["client-device"]`.
   - `VoterAuthOptionsResponse` MUST return `has_hardware_biometric`, `citizen_name`, and `citizen_name_ur`, prioritizing active `WEBAUTHN` credentials over dev `SIMULATED` credentials.
   - `ALLOW_SIMULATED_BIOMETRICS` MUST default to `False` in `base.py` & `production.py` (enabled only in `development.py` / `testing.py`).
2. **MVP Citizen Eligibility (`voters/services.py`, `DEC-002/005`)**:
   - Living (`is_deceased=False`), visually impaired/disabled (`is_disabled=True`), and `civil_status=ACTIVE` only.
   - CNICs are NEVER stored in plaintext: always encrypt with Fernet (`cnic_encrypted`) + index with deterministic HMAC-SHA256 (`cnic_lookup_hash`) + display only `masked_cnic`.
   - Marking a citizen deceased MUST immediately revoke all active `VoterSession` rows.
3. **Disk-Cached Native Urdu & English Neural TTS (`voters/views.py`)**:
   - `POST /api/v1/voters/auth/tts/` synthesizes studio-grade Pakistani Urdu (`ur-PK-UzmaNeural`) and English (`en-GB-SoniaNeural`) MP3 audio via `edge-tts` (with `gTTS` fallback) and caches atomically under `MEDIA_ROOT/tts_cache/{lang}_{sha256[:32]}.mp3` for instant (<5 ms), offline-capable replay.
   - Use natural Pakistani Urdu phrasing with Urdu phonetic key names (`آر`, `ٹیب`, `اسکیپ`, `انٹر`) so neural Urdu speech sounds crisp and native.
   - Keep `python manage.py prewarm_tts_cache` updated whenever core booth phrases change.
   - `PreVotingGuidanceView` MUST return structured 3-part bilingual scripts (`[Screen & Election] + [Next Action] + [Shortcut Cues]`).

---

## 4. Governance, Immutability, Anonymity & Namespace Hygiene

1. **3-Layer Admin Auth & 4-Tier RBAC (`ADR-013`)**: Password → Email OTP (Mailpit/SMTP) → PIN; revocable `AdminSession` (`Bearer` + `HttpOnly` cookie); `Cache-Control: no-store` on auth responses.
2. **Strict Immutability (`US-003`)**: `NonDeletableModel` / `ImmutableModel` enforced at ORM (`.delete()` & bulk `QuerySet.delete()`), DRF (`405 Method Not Allowed`), and Django Admin for `AdministrativeUser`, `AuditEvent`, `Election`, `ElectionEvent`, `Constituency`, `BlockCode`, `Candidate`, `PollingStation`, `NadraCitizen`, `BiometricCredential`, `Voter`, and `AnonymousBallot`.
3. **Ballot Anonymity (`ADR-012`)**: NEVER link `AnonymousBallot` to `Voter`, `NadraCitizen`, `VoterSession`, `VotingParticipation`, or `AdministrativeUser`.
4. **Strict NA-vs-PA Reconciliation (`ADR-016`)**: Block `DRAFT -> SCHEDULED` on any NA vs sum(PA) discrepancy.
5. **Package Namespace**: Blind-signature app is `blind_crypto/` (NEVER create a `cryptography/` Django app that shadows PyPI `cryptography`).

---

## 5. Mandatory Backend Verification Gate (Before Reporting Done or Pushing)

Run inside Docker (`evoting-backend`) on live PostgreSQL 16:
1. `docker exec evoting-backend ruff check .` → **0 errors**.
2. `docker exec evoting-backend python manage.py makemigrations --check --dry-run` → **No changes detected**.
3. `docker exec evoting-backend python manage.py spectacular --file /dev/null --fail-on-warn` → **0 warnings, 0 errors**.
4. `docker exec -e DJANGO_SETTINGS_MODULE=config.settings.testing evoting-backend pytest` → **100% pass** across Unit, Integration, Full-URL Security, Regression, and app suites.
5. **NEVER push to `main` before full verification and explicit user approval.**
