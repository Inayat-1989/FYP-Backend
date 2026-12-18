from django.contrib import admin

from core.admin import AuditTrackedAdminMixin, ImmutableRecordAdminMixin, NonDeletableAdminMixin
from voters.models import (
    BiometricCredential,
    BlockSerialAssignment,
    NadraCitizen,
    Voter,
    VoterPollingAssignment,
    WebAuthnChallenge,
)


@admin.register(NadraCitizen)
class NadraCitizenAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = (
        "full_name",
        "masked_cnic",
        "civil_status",
        "is_disabled",
        "is_deceased",
        "city",
        "block_code",
        "serial_number",
    )
    list_filter = ("is_disabled", "is_deceased", "civil_status", "province", "city")
    search_fields = ("full_name", "full_name_ur", "block_code__code")
    exclude = ("cnic_encrypted", "cnic_lookup_hash")


@admin.register(BlockSerialAssignment)
class BlockSerialAssignmentAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("block_code", "serial_number", "citizen", "created_at")
    list_filter = ("block_code",)
    search_fields = ("block_code__code", "citizen__full_name")


@admin.register(BiometricCredential)
class BiometricCredentialAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("citizen", "biometric_provider", "sign_count", "device_label", "revoked_at", "last_used_at")
    list_filter = ("biometric_provider", "revoked_at")
    search_fields = ("citizen__full_name", "device_label")
    exclude = ("public_key",)


@admin.register(WebAuthnChallenge)
class WebAuthnChallengeAdmin(ImmutableRecordAdminMixin):
    list_display = ("purpose", "auth_method", "citizen", "expires_at", "consumed_at", "created_at")
    list_filter = ("purpose", "auth_method")
    exclude = ("challenge_token_hash", "challenge_b64")


@admin.register(Voter)
class VoterAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = (
        "election",
        "citizen",
        "na_election_constituency",
        "pa_election_constituency",
        "voter_status",
    )
    list_filter = ("election", "voter_status")
    search_fields = ("election__code", "citizen__full_name")


@admin.register(VoterPollingAssignment)
class VoterPollingAssignmentAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("voter", "na_polling_station", "pa_polling_station")
