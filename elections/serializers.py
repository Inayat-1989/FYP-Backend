from rest_framework import serializers

from core.enums import ElectionStatus
from elections.models import Election, ElectionEvent


class ElectionSerializer(serializers.ModelSerializer):
    """Read-only representation of an Election with aggregate counts and freeze status."""

    is_configuration_frozen = serializers.BooleanField(read_only=True)
    is_within_schedule_window = serializers.BooleanField(read_only=True)
    constituency_count = serializers.IntegerField(read_only=True, default=0)
    block_mapping_count = serializers.IntegerField(read_only=True, default=0)
    candidate_count = serializers.IntegerField(read_only=True, default=0)
    polling_station_count = serializers.IntegerField(read_only=True, default=0)
    created_by_username = serializers.CharField(source="created_by.username", read_only=True, default=None)
    updated_by_username = serializers.CharField(source="updated_by.username", read_only=True, default=None)

    class Meta:
        model = Election
        fields = [
            "id",
            "code",
            "title",
            "title_ur",
            "description",
            "status",
            "timezone_name",
            "scheduled_start_at",
            "scheduled_end_at",
            "opened_at",
            "closed_at",
            "frozen_at",
            "certified_at",
            "cancelled_at",
            "reconciliation_verified_at",
            "is_configuration_frozen",
            "is_within_schedule_window",
            "constituency_count",
            "block_mapping_count",
            "candidate_count",
            "polling_station_count",
            "created_at",
            "updated_at",
            "created_by",
            "created_by_username",
            "updated_by",
            "updated_by_username",
        ]
        read_only_fields = fields


class ElectionCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=64)
    title = serializers.CharField(max_length=255)
    title_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    description = serializers.CharField(required=False, allow_blank=True, default="")
    timezone_name = serializers.CharField(max_length=64, required=False, default="Asia/Karachi")
    scheduled_start_at = serializers.DateTimeField()
    scheduled_end_at = serializers.DateTimeField()

    def validate_code(self, value: str) -> str:
        normalized = value.strip().upper()
        if Election.objects.filter(code__iexact=normalized).exists():
            raise serializers.ValidationError("An election with this code already exists.")
        return normalized


class ElectionUpdateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=255, required=False)
    title_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    description = serializers.CharField(required=False, allow_blank=True)
    timezone_name = serializers.CharField(max_length=64, required=False)
    scheduled_start_at = serializers.DateTimeField(required=False)
    scheduled_end_at = serializers.DateTimeField(required=False)


class ElectionTransitionSerializer(serializers.Serializer):
    target_status = serializers.ChoiceField(choices=ElectionStatus.choices)
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class ElectionEventSerializer(serializers.ModelSerializer):
    """Read-only representation of an immutable ElectionEvent."""

    election_code = serializers.CharField(source="election.code", read_only=True)
    actor_username = serializers.CharField(source="actor.username", read_only=True, default=None)

    class Meta:
        model = ElectionEvent
        fields = [
            "id",
            "election",
            "election_code",
            "from_status",
            "to_status",
            "actor",
            "actor_username",
            "reason",
            "metadata",
            "occurred_at",
        ]
        read_only_fields = fields


class ElectionReconciliationSerializer(serializers.Serializer):
    election_id = serializers.UUIDField()
    election_code = serializers.CharField()
    status = serializers.CharField()
    is_reconciled = serializers.BooleanField()
    total_na_constituencies = serializers.IntegerField()
    total_pa_constituencies = serializers.IntegerField()
    total_block_mappings = serializers.IntegerField()
    total_na_expected_voters = serializers.IntegerField()
    total_pa_expected_voters = serializers.IntegerField()
    total_block_na_voters = serializers.IntegerField()
    total_block_pa_voters = serializers.IntegerField()
    na_breakdowns = serializers.ListField(child=serializers.DictField())
    discrepancies = serializers.ListField(child=serializers.DictField())
    checked_at = serializers.DateTimeField()


class ElectionStatusCountSerializer(serializers.Serializer):
    status = serializers.CharField()
    label = serializers.CharField()
    count = serializers.IntegerField()


class ElectionsSummarySerializer(serializers.Serializer):
    generated_at = serializers.DateTimeField()
    total_elections = serializers.IntegerField()
    open_election_id = serializers.UUIDField(allow_null=True)
    open_election_code = serializers.CharField(allow_null=True)
    elections_by_status = ElectionStatusCountSerializer(many=True)
