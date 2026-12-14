from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from rest_framework.test import APIClient

from core.exceptions import (
    ConflictError,
    DomainError,
    ServiceUnavailableError,
    custom_exception_handler,
)
from core.resilience import execute_with_retry
from core.validators import compute_cnic_lookup_hash, normalize_cnic, validate_csv_file_extension


@pytest.mark.django_db
def test_health_check_endpoint_returns_ok_and_request_id():
    client = APIClient()
    response = client.get("/api/v1/health/", HTTP_X_REQUEST_ID="req-test-12345678")
    assert response.status_code == 200
    assert response["X-Request-ID"] == "req-test-12345678"
    assert response.json()["status"] == "ok"
    assert response.json()["database"] == "connected"


def test_cnic_normalization_and_hash_determinism():
    normalized = normalize_cnic("10000-0000000-1")
    assert normalized == "1000000000001"
    assert compute_cnic_lookup_hash(normalized) == compute_cnic_lookup_hash("1000000000001")


def test_invalid_cnic_raises_validation_error():
    with pytest.raises(ValidationError):
        normalize_cnic("12345")


def test_csv_extension_validation():
    validate_csv_file_extension("nadra_citizens.csv")
    with pytest.raises(ValidationError):
        validate_csv_file_extension("nadra_citizens.xlsx")


def test_domain_error_fields_and_exception_handler_envelopes():
    err = DomainError(detail="Invalid state", code="INVALID_STATE", accessible_message="Cannot open yet.")
    assert err.error_code == "INVALID_STATE"
    assert err.accessible_message == "Cannot open yet."

    fake_ctx = {"request": SimpleNamespace(request_id="req-err-9999")}
    conflict_resp = custom_exception_handler(IntegrityError("duplicate key"), fake_ctx)
    assert conflict_resp is not None
    assert conflict_resp.status_code == 409
    assert conflict_resp.data["error"]["code"] == "RESOURCE_CONFLICT"
    assert conflict_resp.data["error"]["request_id"] == "req-err-9999"

    unhandled_resp = custom_exception_handler(RuntimeError("boom"), fake_ctx)
    assert unhandled_resp is not None
    assert unhandled_resp.status_code == 500
    assert unhandled_resp.data["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "boom" not in unhandled_resp.data["error"]["message"]

    assert ConflictError().status_code == 409
    assert ServiceUnavailableError().status_code == 503


def test_execute_with_retry_succeeds_and_falls_back():
    attempts = {"count": 0}

    def flaky_op():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise OSError("temporary disconnect")
        return "recovered"

    assert (
        execute_with_retry(
            flaky_op,
            operation_name="flaky_test",
            retryable_exceptions=(OSError,),
            max_attempts=3,
            base_delay_seconds=0.0,
        )
        == "recovered"
    )
    assert attempts["count"] == 3

    result = execute_with_retry(
        lambda: (_ for _ in ()).throw(OSError("still down")),
        operation_name="fallback_test",
        retryable_exceptions=(OSError,),
        max_attempts=2,
        base_delay_seconds=0.0,
        fallback=lambda exc: f"fallback:{exc}",
    )
    assert result == "fallback:still down"
