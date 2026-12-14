from rest_framework import serializers

from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AssemblyType
from elections.models import Election


class ConstituencySerializer(serializers.ModelSerializer):
    parent_na_code = serializers.CharField(source="parent_na_constituency.code", read_only=True, default=None)
    created_by_username = serializers.CharField(source="created_by.username", read_only=True, default=None)
    updated_by_username = serializers.CharField(source="updated_by.username", read_only=True, default=None)

    class Meta:
        model = Constituency
        fields = [
            "id",
            "code",
            "name",
            "name_ur",
            "assembly_type",
            "parent_na_constituency",
            "parent_na_code",
            "province",
            "district",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "created_by_username",
            "updated_by",
            "updated_by_username",
        ]
        read_only_fields = fields


class ConstituencyCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=32)
    name = serializers.CharField(max_length=255)
    name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    assembly_type = serializers.ChoiceField(choices=AssemblyType.choices)
    parent_na_constituency = serializers.PrimaryKeyRelatedField(
        queryset=Constituency.objects.all(),
        required=False,
        allow_null=True,
        default=None,
    )
    province = serializers.CharField(max_length=100)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)

    def validate_code(self, value: str) -> str:
        cleaned = value.strip().upper()
        if Constituency.objects.filter(code__iexact=cleaned).exists():
            raise serializers.ValidationError("A constituency with this code already exists.")
        return cleaned


class ConstituencyUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255, required=False)
    name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    assembly_type = serializers.ChoiceField(choices=AssemblyType.choices, required=False)
    parent_na_constituency = serializers.PrimaryKeyRelatedField(
        queryset=Constituency.objects.all(),
        required=False,
        allow_null=True,
    )
    province = serializers.CharField(max_length=100, required=False)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)


class BlockCodeSerializer(serializers.ModelSerializer):
    created_by_username = serializers.CharField(source="created_by.username", read_only=True, default=None)
    updated_by_username = serializers.CharField(source="updated_by.username", read_only=True, default=None)

    class Meta:
        model = BlockCode
        fields = [
            "id",
            "code",
            "province",
            "city",
            "district",
            "area_name",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "created_by_username",
            "updated_by",
            "updated_by_username",
        ]
        read_only_fields = fields


class BlockCodeCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=32)
    province = serializers.CharField(max_length=100)
    city = serializers.CharField(max_length=100)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    area_name = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)

    def validate_code(self, value: str) -> str:
        cleaned = value.strip().upper()
        if BlockCode.objects.filter(code__iexact=cleaned).exists():
            raise serializers.ValidationError("A block code with this code already exists.")
        return cleaned


class BlockCodeUpdateSerializer(serializers.Serializer):
    province = serializers.CharField(max_length=100, required=False)
    city = serializers.CharField(max_length=100, required=False)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True)
    area_name = serializers.CharField(max_length=255, required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)


class ElectionConstituencySerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True)
    constituency_code = serializers.CharField(source="constituency.code", read_only=True)
    constituency_name = serializers.CharField(source="constituency.name", read_only=True)
    parent_na_code = serializers.CharField(
        source="constituency.parent_na_constituency.code",
        read_only=True,
        default=None,
    )

    class Meta:
        model = ElectionConstituency
        fields = [
            "id",
            "election",
            "election_code",
            "constituency",
            "constituency_code",
            "constituency_name",
            "parent_na_code",
            "assembly_type",
            "expected_eligible_voters",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class ElectionConstituencyCreateSerializer(serializers.Serializer):
    election = serializers.PrimaryKeyRelatedField(queryset=Election.objects.all())
    constituency = serializers.PrimaryKeyRelatedField(queryset=Constituency.objects.all())
    expected_eligible_voters = serializers.IntegerField(min_value=0, required=False, default=0)
    is_active = serializers.BooleanField(required=False, default=True)


class ElectionConstituencyUpdateSerializer(serializers.Serializer):
    expected_eligible_voters = serializers.IntegerField(min_value=0, required=False)
    is_active = serializers.BooleanField(required=False)


class ElectionBlockMappingSerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True)
    block_code_value = serializers.CharField(source="block_code.code", read_only=True)
    na_constituency_code = serializers.CharField(source="na_election_constituency.constituency.code", read_only=True)
    pa_constituency_code = serializers.CharField(source="pa_election_constituency.constituency.code", read_only=True)

    class Meta:
        model = ElectionBlockMapping
        fields = [
            "id",
            "election",
            "election_code",
            "block_code",
            "block_code_value",
            "na_election_constituency",
            "na_constituency_code",
            "pa_election_constituency",
            "pa_constituency_code",
            "na_voter_count",
            "pa_voter_count",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class ElectionBlockMappingCreateSerializer(serializers.Serializer):
    election = serializers.PrimaryKeyRelatedField(queryset=Election.objects.all())
    block_code = serializers.PrimaryKeyRelatedField(queryset=BlockCode.objects.all())
    na_election_constituency = serializers.PrimaryKeyRelatedField(queryset=ElectionConstituency.objects.all())
    pa_election_constituency = serializers.PrimaryKeyRelatedField(queryset=ElectionConstituency.objects.all())
    na_voter_count = serializers.IntegerField(min_value=0, required=False, default=0)
    pa_voter_count = serializers.IntegerField(min_value=0, required=False, default=0)


class ElectionBlockMappingUpdateSerializer(serializers.Serializer):
    na_election_constituency = serializers.PrimaryKeyRelatedField(
        queryset=ElectionConstituency.objects.all(),
        required=False,
    )
    pa_election_constituency = serializers.PrimaryKeyRelatedField(
        queryset=ElectionConstituency.objects.all(),
        required=False,
    )
    na_voter_count = serializers.IntegerField(min_value=0, required=False)
    pa_voter_count = serializers.IntegerField(min_value=0, required=False)
