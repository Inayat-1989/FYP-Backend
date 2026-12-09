from django.db import models


class AdminRole(models.TextChoices):
    CREATOR_SUPERUSER = "CREATOR_SUPERUSER", "Creator Superuser"
    SUPER_ADMIN = "SUPER_ADMIN", "Super Admin"
    ELECTION_MANAGER = "ELECTION_MANAGER", "Election Manager"
    VIEWER = "VIEWER", "Viewer"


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
