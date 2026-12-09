import pytest
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from core.exceptions import DomainError
from core.validators import compute_cnic_lookup_hash, normalize_cnic, validate_csv_file_extension


@pytest.mark.django_db
def test_health_check_endpoint_returns_ok():
    client = APIClient()
    response = client.get("/api/v1/health/")
    assert response.status_code == 200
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


def test_domain_error_fields():
    err = DomainError(detail="Invalid state", code="INVALID_STATE", accessible_message="Cannot open yet.")
    assert err.error_code == "INVALID_STATE"
    assert err.accessible_message == "Cannot open yet."
