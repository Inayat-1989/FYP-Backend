from django.contrib import admin

from core.admin import NonDeletableAdminMixin
from results.models import CandidateTally, ConstituencyResult


@admin.register(CandidateTally)
class CandidateTallyAdmin(NonDeletableAdminMixin):
    list_display = ("election", "election_constituency", "election_candidate", "vote_count", "vote_share_percent")
    list_filter = ("election",)


@admin.register(ConstituencyResult)
class ConstituencyResultAdmin(NonDeletableAdminMixin):
    list_display = (
        "election",
        "election_constituency",
        "total_participation_count",
        "total_anonymous_ballots",
        "is_reconciled",
        "winner_candidate",
        "is_tie",
    )
    list_filter = ("election", "is_reconciled", "is_tie")
