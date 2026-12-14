from django.contrib import admin

from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.admin import AuditTrackedAdminMixin, NonDeletableAdminMixin


@admin.register(Constituency)
class ConstituencyAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("code", "name", "assembly_type", "parent_na_constituency", "province", "is_active")
    list_filter = ("assembly_type", "province", "is_active")
    search_fields = ("code", "name", "name_ur", "district")


@admin.register(BlockCode)
class BlockCodeAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("code", "city", "province", "district", "is_active")
    list_filter = ("province", "city", "is_active")
    search_fields = ("code", "city", "area_name")


@admin.register(ElectionConstituency)
class ElectionConstituencyAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("election", "constituency", "assembly_type", "expected_eligible_voters", "is_active")
    list_filter = ("assembly_type", "is_active", "election")
    search_fields = ("election__code", "constituency__code", "constituency__name")


@admin.register(ElectionBlockMapping)
class ElectionBlockMappingAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = (
        "election",
        "block_code",
        "na_election_constituency",
        "pa_election_constituency",
        "na_voter_count",
        "pa_voter_count",
    )
    list_filter = ("election",)
    search_fields = ("election__code", "block_code__code")
