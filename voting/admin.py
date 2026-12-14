from django.contrib import admin

from core.admin import ImmutableRecordAdminMixin, NonDeletableAdminMixin
from voting.models import AnonymousBallot, BallotIssuance, BallotStyle, VoterSession, VotingParticipation


@admin.register(VoterSession)
class VoterSessionAdmin(NonDeletableAdminMixin):
    list_display = ("voter", "auth_method", "issued_at", "last_activity_at", "expires_at", "revoked_at")
    list_filter = ("auth_method",)
    readonly_fields = ("token_hash", "issued_at", "created_at", "updated_at")


@admin.register(BallotStyle)
class BallotStyleAdmin(NonDeletableAdminMixin):
    list_display = ("election", "election_constituency", "title", "is_active")
    list_filter = ("election", "is_active")


@admin.register(VotingParticipation)
class VotingParticipationAdmin(NonDeletableAdminMixin):
    list_display = ("election", "voter", "election_constituency", "assembly_type", "authorized_at")
    list_filter = ("election", "assembly_type")
    readonly_fields = ("authorized_at", "created_at", "updated_at")


@admin.register(BallotIssuance)
class BallotIssuanceAdmin(ImmutableRecordAdminMixin):
    list_display = ("election", "election_constituency", "assembly_type", "key_fingerprint", "issued_at")
    list_filter = ("election", "assembly_type")


@admin.register(AnonymousBallot)
class AnonymousBallotAdmin(ImmutableRecordAdminMixin):
    list_display = (
        "election",
        "election_constituency",
        "assembly_type",
        "receipt_code",
        "signature_verified",
        "cast_at",
    )
    list_filter = ("election", "assembly_type")
    readonly_fields = ("token_hash", "receipt_code", "cast_at")
