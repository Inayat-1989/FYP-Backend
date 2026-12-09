import pytest
from django.contrib.auth import get_user_model

from core.enums import AdminRole


@pytest.mark.django_db
def test_administrative_user_roles_and_effective_otp_email():
    user_model = get_user_model()
    user = user_model.objects.create_user(
        username="creator",
        email="creator@example.com",
        password="VeryStrongPassword123!",
        role=AdminRole.CREATOR_SUPERUSER,
    )
    assert user.effective_otp_email == "creator@example.com"

    user.otp_email = "otp@example.com"
    user.save()
    assert user.effective_otp_email == "otp@example.com"
    assert user.role == AdminRole.CREATOR_SUPERUSER
