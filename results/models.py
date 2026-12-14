from decimal import Decimal

from django.db import models

from core.models import AuditTrackedModel, NonDeletableManager, NonDeletableModel


class CandidateTally(NonDeletableModel, AuditTrackedModel):
    """Computed per-candidate vote tally for a constituency after election close (US-013)."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="candidate_tallies",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="candidate_tallies",
    )
    election_candidate = models.ForeignKey(
        "candidates.ElectionCandidate",
        on_delete=models.PROTECT,
        related_name="tallies",
    )
    vote_count = models.PositiveIntegerField(default=0)
    vote_share_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))
    computed_at = models.DateTimeField(auto_now=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election_constituency", "-vote_count", "election_candidate__ballot_position"]
        verbose_name_plural = "candidate tallies"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "election_constituency", "election_candidate"],
                name="uq_tally_election_ec_candidate",
            ),
        ]

    def __str__(self) -> str:
        return f"Tally({self.election_candidate.candidate.full_name}: {self.vote_count})"


class ConstituencyResult(NonDeletableModel, AuditTrackedModel):
    """Per-constituency Participation-vs-AnonymousBallot reconciliation & certified outcome (US-013)."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="constituency_results",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="results",
    )
    total_participation_count = models.PositiveIntegerField(default=0)
    total_anonymous_ballots = models.PositiveIntegerField(default=0)
    discrepancy_count = models.IntegerField(default=0)
    is_reconciled = models.BooleanField(default=True, db_index=True)
    winner_candidate = models.ForeignKey(
        "candidates.ElectionCandidate",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="won_constituencies",
    )
    is_tie = models.BooleanField(default=False)
    certified_at = models.DateTimeField(null=True, blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "election_constituency__constituency__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "election_constituency"],
                name="uq_result_election_constituency",
            ),
        ]

    def __str__(self) -> str:
        return f"Result({self.election.code} / {self.election_constituency.constituency.code})"
