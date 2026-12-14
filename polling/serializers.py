from rest_framework import serializers

from constituencies.models import BlockCode, ElectionConstituency
from elections.models import Election
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)


class PollingStationSerializer(serializers.ModelSerializer):
    class Meta:
        model = PollingStation
        fields = [
            "id",
            "code",
            "name",
            "name_ur",
            "province",
            "city",
            "address",
            "is_accessible_venue",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class PollingStationCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=32)
    name = serializers.CharField(max_length=255)
    name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    province = serializers.CharField(max_length=100)
    city = serializers.CharField(max_length=100)
    address = serializers.CharField(required=False, allow_blank=True, default="")
    is_accessible_venue = serializers.BooleanField(required=False, default=True)
    is_active = serializers.BooleanField(required=False, default=True)

    def validate_code(self, value: str) -> str:
        cleaned = value.strip().upper()
        if PollingStation.objects.filter(code__iexact=cleaned).exists():
            raise serializers.ValidationError("A polling station with this code already exists.")
        return cleaned


class PollingStationUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255, required=False)
    name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    province = serializers.CharField(max_length=100, required=False)
    city = serializers.CharField(max_length=100, required=False)
    address = serializers.CharField(required=False, allow_blank=True)
    is_accessible_venue = serializers.BooleanField(required=False)
    is_active = serializers.BooleanField(required=False)


class ElectionPollingStationSerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True)
    polling_station_code = serializers.CharField(source="polling_station.code", read_only=True)
    polling_station_name = serializers.CharField(source="polling_station.name", read_only=True)

    class Meta:
        model = ElectionPollingStation
        fields = [
            "id",
            "election",
            "election_code",
            "polling_station",
            "polling_station_code",
            "polling_station_name",
            "booth_count",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class ElectionPollingStationCreateSerializer(serializers.Serializer):
    election = serializers.PrimaryKeyRelatedField(queryset=Election.objects.all())
    polling_station = serializers.PrimaryKeyRelatedField(queryset=PollingStation.objects.all())
    booth_count = serializers.IntegerField(min_value=1, max_value=100, required=False, default=1)
    is_active = serializers.BooleanField(required=False, default=True)


class ElectionPollingStationUpdateSerializer(serializers.Serializer):
    booth_count = serializers.IntegerField(min_value=1, max_value=100, required=False)
    is_active = serializers.BooleanField(required=False)


class PollingStationConstituencySerializer(serializers.ModelSerializer):
    election_id = serializers.UUIDField(source="election_polling_station.election_id", read_only=True)
    polling_station_code = serializers.CharField(
        source="election_polling_station.polling_station.code",
        read_only=True,
    )
    constituency_code = serializers.CharField(source="election_constituency.constituency.code", read_only=True)
    assembly_type = serializers.CharField(source="election_constituency.assembly_type", read_only=True)

    class Meta:
        model = PollingStationConstituency
        fields = [
            "id",
            "election_id",
            "election_polling_station",
            "polling_station_code",
            "election_constituency",
            "constituency_code",
            "assembly_type",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class PollingStationConstituencyCreateSerializer(serializers.Serializer):
    election_polling_station = serializers.PrimaryKeyRelatedField(queryset=ElectionPollingStation.objects.all())
    election_constituency = serializers.PrimaryKeyRelatedField(queryset=ElectionConstituency.objects.all())


class PollingStationSerialRangeSerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True)
    block_code_value = serializers.CharField(source="block_code.code", read_only=True)
    polling_station_code = serializers.CharField(
        source="polling_station_constituency.election_polling_station.polling_station.code",
        read_only=True,
    )
    constituency_code = serializers.CharField(
        source="polling_station_constituency.election_constituency.constituency.code",
        read_only=True,
    )
    assembly_type = serializers.CharField(
        source="polling_station_constituency.election_constituency.assembly_type",
        read_only=True,
    )
    capacity = serializers.IntegerField(read_only=True)

    class Meta:
        model = PollingStationSerialRange
        fields = [
            "id",
            "election",
            "election_code",
            "polling_station_constituency",
            "polling_station_code",
            "constituency_code",
            "assembly_type",
            "block_code",
            "block_code_value",
            "serial_start",
            "serial_end",
            "capacity",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class PollingStationSerialRangeCreateSerializer(serializers.Serializer):
    election = serializers.PrimaryKeyRelatedField(queryset=Election.objects.all(), required=False)
    polling_station_constituency = serializers.PrimaryKeyRelatedField(queryset=PollingStationConstituency.objects.all())
    block_code = serializers.PrimaryKeyRelatedField(queryset=BlockCode.objects.all())
    serial_start = serializers.IntegerField(min_value=1)
    serial_end = serializers.IntegerField(min_value=1)


class PollingStationSerialRangeUpdateSerializer(serializers.Serializer):
    polling_station_constituency = serializers.PrimaryKeyRelatedField(
        queryset=PollingStationConstituency.objects.all(),
        required=False,
    )
    block_code = serializers.PrimaryKeyRelatedField(queryset=BlockCode.objects.all(), required=False)
    serial_start = serializers.IntegerField(min_value=1, required=False)
    serial_end = serializers.IntegerField(min_value=1, required=False)
