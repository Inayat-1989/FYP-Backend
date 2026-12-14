from django.db import models

from core.models import AuditTrackedModel, NonDeletableManager, NonDeletableModel


class ConstituencySigningKey(NonDeletableModel, AuditTrackedModel):
    """Per-(Election, ElectionConstituency) 2048-bit RSA keypair for ADR-012 blind-signed ballots."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="signing_keys",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="signing_keys",
    )
    public_modulus_hex = models.TextField(
        help_text="Hex-encoded RSA modulus n exposed to voting booth clients for local token blinding.",
    )
    public_exponent = models.PositiveIntegerField(default=65537)
    private_d_encrypted = models.TextField(
        help_text="Fernet-encrypted hex RSA private exponent d; NEVER exposed via API.",
    )
    key_size_bits = models.PositiveSmallIntegerField(default=2048)
    key_fingerprint_sha256 = models.CharField(max_length=64, unique=True, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "election_constituency"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "election_constituency"],
                name="uq_signing_key_election_constituency",
            ),
        ]

    def __str__(self) -> str:
        return f"RSAKey({self.election.code} / {self.election_constituency.constituency.code})"
