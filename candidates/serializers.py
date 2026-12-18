from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from constituencies.models import ElectionConstituency
from core.validators import validate_electoral_media_upload
from elections.models import Election


def _media_url_for_file(file_field, fallback_path: str = "") -> str | None:
    media_prefix = "/" + str(getattr(settings, "MEDIA_URL", "media/")).lstrip("/")
    if file_field and getattr(file_field, "name", ""):
        name = str(file_field.name).lstrip("/")
        return f"{media_prefix}{name}"
    if fallback_path:
        cleaned = fallback_path.strip()
        if cleaned.startswith(("http://", "https://", "/")):
            return cleaned
        return f"{media_prefix}{cleaned.lstrip('/')}"
    return None


def _validate_media_field(value):
    if value is None:
        return value
    try:
        validate_electoral_media_upload(value)
    except DjangoValidationError as exc:
        raise serializers.ValidationError("; ".join(exc.messages)) from exc
    return value


class PoliticalPartySerializer(serializers.ModelSerializer):
    flag_image_url = serializers.SerializerMethodField()

    class Meta:
        model = PoliticalParty
        fields = [
            "id",
            "code",
            "name",
            "name_ur",
            "short_name",
            "flag_image_url",
            "is_independent_group",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields

    def get_flag_image_url(self, obj: PoliticalParty) -> str | None:
        return _media_url_for_file(obj.flag_image)


class PoliticalPartyCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=32)
    name = serializers.CharField(max_length=255)
    name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    short_name = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    flag_image = serializers.FileField(required=False, allow_null=True)
    is_independent_group = serializers.BooleanField(required=False, default=False)
    is_active = serializers.BooleanField(required=False, default=True)

    def validate_flag_image(self, value):
        return _validate_media_field(value)

    def validate_code(self, value: str) -> str:
        cleaned = value.strip().upper()
        if PoliticalParty.objects.filter(code__iexact=cleaned).exists():
            raise serializers.ValidationError("A political party with this code already exists.")
        return cleaned

    def validate_name(self, value: str) -> str:
        cleaned = value.strip()
        if PoliticalParty.objects.filter(name__iexact=cleaned).exists():
            raise serializers.ValidationError("A political party with this name already exists.")
        return cleaned


class PoliticalPartyUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255, required=False)
    name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    short_name = serializers.CharField(max_length=64, required=False, allow_blank=True)
    flag_image = serializers.FileField(required=False, allow_null=True)
    is_independent_group = serializers.BooleanField(required=False)
    is_active = serializers.BooleanField(required=False)

    def validate_flag_image(self, value):
        return _validate_media_field(value)


class ElectoralSymbolSerializer(serializers.ModelSerializer):
    party_code = serializers.CharField(source="party.code", read_only=True, default=None)
    symbol_image_url = serializers.SerializerMethodField()

    class Meta:
        model = ElectoralSymbol
        fields = [
            "id",
            "code",
            "name",
            "name_ur",
            "party",
            "party_code",
            "image_path",
            "symbol_image_url",
            "tts_label",
            "tts_label_ur",
            "accessible_description",
            "accessible_description_ur",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields

    def get_symbol_image_url(self, obj: ElectoralSymbol) -> str | None:
        return _media_url_for_file(obj.symbol_image, obj.image_path)


class ElectoralSymbolCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=64)
    name = serializers.CharField(max_length=128)
    name_ur = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    party = serializers.PrimaryKeyRelatedField(
        queryset=PoliticalParty.objects.all(),
        required=False,
        allow_null=True,
        default=None,
    )
    image_path = serializers.CharField(max_length=512, required=False, allow_blank=True, default="")
    symbol_image = serializers.FileField(required=False, allow_null=True)
    tts_label = serializers.CharField(max_length=255)
    tts_label_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    accessible_description = serializers.CharField()
    accessible_description_ur = serializers.CharField(required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)

    def validate_symbol_image(self, value):
        return _validate_media_field(value)

    def validate_code(self, value: str) -> str:
        cleaned = value.strip().upper()
        if ElectoralSymbol.objects.filter(code__iexact=cleaned).exists():
            raise serializers.ValidationError("An electoral symbol with this code already exists.")
        return cleaned

    def validate_name(self, value: str) -> str:
        cleaned = value.strip()
        if ElectoralSymbol.objects.filter(name__iexact=cleaned).exists():
            raise serializers.ValidationError("An electoral symbol with this name already exists.")
        return cleaned


class ElectoralSymbolUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=128, required=False)
    name_ur = serializers.CharField(max_length=128, required=False, allow_blank=True)
    party = serializers.PrimaryKeyRelatedField(
        queryset=PoliticalParty.objects.all(),
        required=False,
        allow_null=True,
    )
    image_path = serializers.CharField(max_length=512, required=False, allow_blank=True)
    symbol_image = serializers.FileField(required=False, allow_null=True)
    tts_label = serializers.CharField(max_length=255, required=False)
    tts_label_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    accessible_description = serializers.CharField(required=False)
    accessible_description_ur = serializers.CharField(required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)

    def validate_symbol_image(self, value):
        return _validate_media_field(value)


class CandidateSerializer(serializers.ModelSerializer):
    party_code = serializers.CharField(source="party.code", read_only=True, default=None)
    party_name = serializers.CharField(source="party.name", read_only=True, default=None)

    class Meta:
        model = Candidate
        fields = [
            "id",
            "full_name",
            "full_name_ur",
            "party",
            "party_code",
            "party_name",
            "biography",
            "is_active",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class CandidateCreateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=255)
    full_name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    cnic = serializers.CharField(max_length=20, required=False, allow_blank=True, default="", write_only=True)
    party = serializers.PrimaryKeyRelatedField(
        queryset=PoliticalParty.objects.all(),
        required=False,
        allow_null=True,
        default=None,
    )
    biography = serializers.CharField(required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)


class CandidateUpdateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=255, required=False)
    full_name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    party = serializers.PrimaryKeyRelatedField(
        queryset=PoliticalParty.objects.all(),
        required=False,
        allow_null=True,
    )
    biography = serializers.CharField(required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)


class ElectionCandidateSerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True)
    constituency_code = serializers.CharField(source="election_constituency.constituency.code", read_only=True)
    assembly_type = serializers.CharField(source="election_constituency.assembly_type", read_only=True)
    candidate_name = serializers.CharField(source="candidate.full_name", read_only=True)
    candidate_name_ur = serializers.CharField(source="candidate.full_name_ur", read_only=True)
    party_code = serializers.CharField(source="party.code", read_only=True, default=None)
    party_name = serializers.CharField(source="party.name", read_only=True, default=None)
    party_flag_url = serializers.SerializerMethodField()
    symbol_code = serializers.CharField(source="symbol.code", read_only=True)
    symbol_name = serializers.CharField(source="symbol.name", read_only=True)
    symbol_image_url = serializers.SerializerMethodField()
    symbol_tts_label = serializers.CharField(source="symbol.tts_label", read_only=True)
    symbol_tts_label_ur = serializers.CharField(source="symbol.tts_label_ur", read_only=True)

    class Meta:
        model = ElectionCandidate
        fields = [
            "id",
            "election",
            "election_code",
            "election_constituency",
            "constituency_code",
            "assembly_type",
            "candidate",
            "candidate_name",
            "candidate_name_ur",
            "party",
            "party_code",
            "party_name",
            "party_flag_url",
            "symbol",
            "symbol_code",
            "symbol_name",
            "symbol_image_url",
            "symbol_tts_label",
            "symbol_tts_label_ur",
            "ballot_position",
            "is_approved",
            "tts_label",
            "tts_label_ur",
            "accessible_description",
            "accessible_description_ur",
            "confirmation_prompt",
            "confirmation_prompt_ur",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields

    def get_party_flag_url(self, obj: ElectionCandidate) -> str | None:
        return _media_url_for_file(obj.party.flag_image) if obj.party else None

    def get_symbol_image_url(self, obj: ElectionCandidate) -> str | None:
        return _media_url_for_file(obj.symbol.symbol_image, obj.symbol.image_path)


class ElectionCandidateCreateSerializer(serializers.Serializer):
    election = serializers.PrimaryKeyRelatedField(queryset=Election.objects.all(), required=False)
    election_constituency = serializers.PrimaryKeyRelatedField(queryset=ElectionConstituency.objects.all())
    candidate = serializers.PrimaryKeyRelatedField(queryset=Candidate.objects.all())
    party = serializers.PrimaryKeyRelatedField(
        queryset=PoliticalParty.objects.all(),
        required=False,
        allow_null=True,
    )
    symbol = serializers.PrimaryKeyRelatedField(queryset=ElectoralSymbol.objects.all())
    ballot_position = serializers.IntegerField(min_value=1, max_value=999)
    is_approved = serializers.BooleanField(required=False, default=True)
    tts_label = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    tts_label_ur = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    accessible_description = serializers.CharField(required=False, allow_blank=True, default="")
    accessible_description_ur = serializers.CharField(required=False, allow_blank=True, default="")
    confirmation_prompt = serializers.CharField(max_length=400, required=False, allow_blank=True, default="")
    confirmation_prompt_ur = serializers.CharField(max_length=400, required=False, allow_blank=True, default="")


class ElectionCandidateUpdateSerializer(serializers.Serializer):
    party = serializers.PrimaryKeyRelatedField(
        queryset=PoliticalParty.objects.all(),
        required=False,
        allow_null=True,
    )
    symbol = serializers.PrimaryKeyRelatedField(queryset=ElectoralSymbol.objects.all(), required=False)
    ballot_position = serializers.IntegerField(min_value=1, max_value=999, required=False)
    is_approved = serializers.BooleanField(required=False)
    tts_label = serializers.CharField(max_length=300, required=False, allow_blank=True)
    tts_label_ur = serializers.CharField(max_length=300, required=False, allow_blank=True)
    accessible_description = serializers.CharField(required=False, allow_blank=True)
    accessible_description_ur = serializers.CharField(required=False, allow_blank=True)
    confirmation_prompt = serializers.CharField(max_length=400, required=False, allow_blank=True)
    confirmation_prompt_ur = serializers.CharField(max_length=400, required=False, allow_blank=True)
