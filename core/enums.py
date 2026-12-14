from django.db import models


class AdminRole(models.TextChoices):
    CREATOR_SUPERUSER = "CREATOR_SUPERUSER", "Creator Superuser"
    SUPER_ADMIN = "SUPER_ADMIN", "Super Admin"
    ELECTION_MANAGER = "ELECTION_MANAGER", "Election Manager"
    VIEWER = "VIEWER", "Viewer"


ADMIN_ROLE_RANK: dict[str, int] = {
    AdminRole.VIEWER: 1,
    AdminRole.ELECTION_MANAGER: 2,
    AdminRole.SUPER_ADMIN: 3,
    AdminRole.CREATOR_SUPERUSER: 4,
}


class AdminAuthStage(models.TextChoices):
    PASSWORD_VERIFIED = "PASSWORD_VERIFIED", "Password Verified (Awaiting Email OTP)"
    OTP_VERIFIED = "OTP_VERIFIED", "OTP Verified (Awaiting PIN)"
    COMPLETED = "COMPLETED", "Completed (Session Issued)"
    FAILED = "FAILED", "Failed / Locked"
    EXPIRED = "EXPIRED", "Expired"


class AssemblyType(models.TextChoices):
    NATIONAL = "NATIONAL", "National Assembly (NA)"
    PROVINCIAL = "PROVINCIAL", "Provincial Assembly (PA)"


class ElectionStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    SCHEDULED = "SCHEDULED", "Scheduled"
    OPEN = "OPEN", "Open"
    SUSPENDED = "SUSPENDED", "Suspended"
    CLOSED = "CLOSED", "Closed"
    TALLYING = "TALLYING", "Tallying"
    CERTIFIED = "CERTIFIED", "Certified"
    CANCELLED = "CANCELLED", "Cancelled"


class CivilStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    SUSPENDED = "SUSPENDED", "Suspended"


class BiometricProvider(models.TextChoices):
    WEBAUTHN = "WEBAUTHN", "WebAuthn / FIDO2"
    SIMULATED = "SIMULATED", "Simulated Demo Provider"


class AuthMethod(models.TextChoices):
    FINGERPRINT_FIRST = "FINGERPRINT_FIRST", "Fingerprint First"
    CNIC_FIRST = "CNIC_FIRST", "CNIC First"
