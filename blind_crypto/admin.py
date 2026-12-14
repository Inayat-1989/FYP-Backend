from django.contrib import admin

from blind_crypto.models import ConstituencySigningKey
from core.admin import NonDeletableAdminMixin


@admin.register(ConstituencySigningKey)
class ConstituencySigningKeyAdmin(NonDeletableAdminMixin):
    list_display = (
        "election",
        "election_constituency",
        "key_size_bits",
        "key_fingerprint_sha256",
        "is_active",
        "created_at",
    )
    list_filter = ("election", "is_active")
    readonly_fields = (
        "public_modulus_hex",
        "public_exponent",
        "key_size_bits",
        "key_fingerprint_sha256",
        "created_at",
        "updated_at",
    )
    exclude = ("private_d_encrypted",)
