from django.contrib import admin

from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from core.admin import AuditTrackedAdminMixin, NonDeletableAdminMixin


@admin.register(PoliticalParty)
class PoliticalPartyAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("code", "name", "short_name", "is_independent_group", "is_active")
    list_filter = ("is_independent_group", "is_active")
    search_fields = ("code", "name", "name_ur")


@admin.register(ElectoralSymbol)
class ElectoralSymbolAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("code", "name", "party", "tts_label", "is_active")
    list_filter = ("is_active", "party")
    search_fields = ("code", "name", "tts_label", "tts_label_ur")


@admin.register(Candidate)
class CandidateAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("full_name", "party", "is_active", "created_at")
    list_filter = ("is_active", "party")
    search_fields = ("full_name", "full_name_ur")


@admin.register(ElectionCandidate)
class ElectionCandidateAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = (
        "election",
        "election_constituency",
        "ballot_position",
        "candidate",
        "symbol",
        "is_approved",
    )
    list_filter = ("election", "is_approved")
    search_fields = ("election__code", "candidate__full_name", "symbol__code")
