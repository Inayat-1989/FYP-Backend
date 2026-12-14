from django.contrib import admin

from core.admin import AuditTrackedAdminMixin, NonDeletableAdminMixin
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)


@admin.register(PollingStation)
class PollingStationAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("code", "name", "city", "province", "is_accessible_venue", "is_active")
    list_filter = ("province", "city", "is_accessible_venue", "is_active")
    search_fields = ("code", "name", "name_ur", "address")


@admin.register(ElectionPollingStation)
class ElectionPollingStationAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("election", "polling_station", "booth_count", "is_active")
    list_filter = ("election", "is_active")
    search_fields = ("election__code", "polling_station__code")


@admin.register(PollingStationConstituency)
class PollingStationConstituencyAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("election_polling_station", "election_constituency")
    search_fields = (
        "election_polling_station__polling_station__code",
        "election_constituency__constituency__code",
    )


@admin.register(PollingStationSerialRange)
class PollingStationSerialRangeAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = ("election", "block_code", "polling_station_constituency", "serial_start", "serial_end")
    list_filter = ("election",)
    search_fields = ("election__code", "block_code__code")
