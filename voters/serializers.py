from rest_framework import serializers

from constituencies.models import BlockCode
from core.enums import AuthMethod, BiometricProvider, CivilStatus
from voters.models import BiometricCredential, BlockSerialAssignment, NadraCitizen, Voter
from voting.models import VoterSession


class NadraCitizenSerializer(serializers.ModelSerializer):
    """Read-only citizen serializer (masks CNIC; NEVER exposes cnic_encrypted or cnic_lookup_hash)."""

    masked_cnic = serializers.CharField(read_only=True)
    is_eligible_for_mvp_voting = serializers.BooleanField(read_only=True)
    block_code_value = serializers.CharField(source="block_code.code", read_only=True)

    class Meta:
        model = NadraCitizen
        fields = [
            "id",
            "masked_cnic",
            "full_name",
            "full_name_ur",
            "civil_status",
            "is_disabled",
            "is_deceased",
            "is_eligible_for_mvp_voting",
            "province",
            "city",
            "district",
            "block_code",
            "block_code_value",
            "serial_number",
            "preferred_language",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class NadraCitizenCreateSerializer(serializers.Serializer):
    cnic = serializers.CharField(max_length=20, write_only=True)
    full_name = serializers.CharField(max_length=255)
    full_name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    civil_status = serializers.ChoiceField(choices=CivilStatus.choices, required=False, default=CivilStatus.ACTIVE)
    is_disabled = serializers.BooleanField(required=False, default=True)
    is_deceased = serializers.BooleanField(required=False, default=False)
    province = serializers.CharField(max_length=100)
    city = serializers.CharField(max_length=100)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    block_code = serializers.PrimaryKeyRelatedField(queryset=BlockCode.objects.all())
    serial_number = serializers.IntegerField(min_value=1)
    preferred_language = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], default="en")


class NadraCitizenUpdateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=255, required=False)
    full_name_ur = serializers.CharField(max_length=255, required=False, allow_blank=True)
    civil_status = serializers.ChoiceField(choices=CivilStatus.choices, required=False)
    is_disabled = serializers.BooleanField(required=False)
    is_deceased = serializers.BooleanField(required=False)
    province = serializers.CharField(max_length=100, required=False)
    city = serializers.CharField(max_length=100, required=False)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True)
    block_code = serializers.PrimaryKeyRelatedField(queryset=BlockCode.objects.all(), required=False)
    serial_number = serializers.IntegerField(min_value=1, required=False)
    preferred_language = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], required=False)


class BlockSerialAssignmentSerializer(serializers.ModelSerializer):
    block_code_value = serializers.CharField(source="block_code.code", read_only=True)
    citizen_name = serializers.CharField(source="citizen.full_name", read_only=True)
    citizen_masked_cnic = serializers.CharField(source="citizen.masked_cnic", read_only=True)

    class Meta:
        model = BlockSerialAssignment
        fields = [
            "id",
            "block_code",
            "block_code_value",
            "serial_number",
            "citizen",
            "citizen_name",
            "citizen_masked_cnic",
            "created_at",
            "updated_at",
            "created_by",
            "updated_by",
        ]
        read_only_fields = fields


class BiometricCredentialSerializer(serializers.ModelSerializer):
    citizen_name = serializers.CharField(source="citizen.full_name", read_only=True)
    citizen_masked_cnic = serializers.CharField(source="citizen.masked_cnic", read_only=True)
    is_active_credential = serializers.BooleanField(read_only=True)
    revoked_by_username = serializers.CharField(source="revoked_by.username", read_only=True, default=None)

    class Meta:
        model = BiometricCredential
        fields = [
            "id",
            "citizen",
            "citizen_name",
            "citizen_masked_cnic",
            "credential_id",
            "sign_count",
            "aaguid",
            "device_label",
            "biometric_provider",
            "is_active_credential",
            "revoked_at",
            "revoked_by",
            "revoked_by_username",
            "revocation_reason",
            "last_used_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class BiometricCredentialRevokeRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, allow_null=True, default="")


class ElectionVoterSerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True)
    citizen_name = serializers.CharField(source="citizen.full_name", read_only=True)
    citizen_masked_cnic = serializers.CharField(source="citizen.masked_cnic", read_only=True)
    na_constituency_code = serializers.CharField(source="na_election_constituency.constituency.code", read_only=True)
    pa_constituency_code = serializers.CharField(source="pa_election_constituency.constituency.code", read_only=True)
    na_polling_station_code = serializers.SerializerMethodField()
    pa_polling_station_code = serializers.SerializerMethodField()

    class Meta:
        model = Voter
        fields = [
            "id",
            "election",
            "election_code",
            "citizen",
            "citizen_name",
            "citizen_masked_cnic",
            "na_election_constituency",
            "na_constituency_code",
            "pa_election_constituency",
            "pa_constituency_code",
            "na_polling_station_code",
            "pa_polling_station_code",
            "voter_status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_na_polling_station_code(self, obj: Voter) -> str | None:
        assignment = getattr(obj, "polling_assignment", None)
        if assignment and assignment.na_polling_station:
            return assignment.na_polling_station.polling_station.code
        return None

    def get_pa_polling_station_code(self, obj: Voter) -> str | None:
        assignment = getattr(obj, "polling_assignment", None)
        if assignment and assignment.pa_polling_station:
            return assignment.pa_polling_station.polling_station.code
        return None


class BiometricRegisterOptionsRequestSerializer(serializers.Serializer):
    citizen = serializers.PrimaryKeyRelatedField(queryset=NadraCitizen.objects.all())


class BiometricRegisterOptionsResponseSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()
    challenge = serializers.CharField()
    expires_at = serializers.DateTimeField()
    citizen_id = serializers.UUIDField()
    public_key_options = serializers.DictField()


class BiometricRegisterVerifyRequestSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()
    credential = serializers.DictField()
    biometric_provider = serializers.ChoiceField(
        choices=BiometricProvider.choices,
        required=False,
        default=BiometricProvider.WEBAUTHN,
    )
    device_label = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")


class VoterAuthOptionsRequestSerializer(serializers.Serializer):
    auth_method = serializers.ChoiceField(choices=AuthMethod.choices)
    cnic = serializers.CharField(max_length=20, required=False, allow_blank=True, default="", write_only=True)


class VoterAuthOptionsResponseSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()
    challenge = serializers.CharField()
    auth_method = serializers.CharField()
    election_code = serializers.CharField()
    expires_at = serializers.DateTimeField()
    public_key_options = serializers.DictField()
    citizen_name = serializers.CharField(required=False, allow_null=True, default=None)
    citizen_name_ur = serializers.CharField(required=False, allow_null=True, default=None)
    has_hardware_biometric = serializers.BooleanField(required=False, default=True)


class VoterAuthVerifyRequestSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()
    credential = serializers.DictField()
    biometric_provider = serializers.ChoiceField(
        choices=BiometricProvider.choices,
        required=False,
        default=BiometricProvider.WEBAUTHN,
    )


class VoterSessionSerializer(serializers.ModelSerializer):
    remaining_seconds = serializers.IntegerField(read_only=True)
    is_active_session = serializers.BooleanField(read_only=True)

    class Meta:
        model = VoterSession
        fields = [
            "id",
            "auth_method",
            "issued_at",
            "last_activity_at",
            "expires_at",
            "remaining_seconds",
            "is_active_session",
        ]
        read_only_fields = fields


class VoterAuthVerifyResponseSerializer(serializers.Serializer):
    access_token = serializers.CharField()
    token_type = serializers.CharField()
    session = VoterSessionSerializer()
    voter = ElectionVoterSerializer()
    navigation_hints = serializers.ListField(child=serializers.DictField())


class VoterSessionMeResponseSerializer(serializers.Serializer):
    session = VoterSessionSerializer()
    voter = ElectionVoterSerializer()
    navigation_hints = serializers.ListField(child=serializers.DictField())


class PreVotingGuidanceResponseSerializer(serializers.Serializer):
    has_open_election = serializers.BooleanField()
    election_code = serializers.CharField(allow_null=True)
    election_title = serializers.CharField(allow_null=True)
    election_title_ur = serializers.CharField(allow_null=True)
    tts_welcome_en = serializers.CharField()
    tts_welcome_ur = serializers.CharField()
    supported_auth_methods = serializers.ListField(child=serializers.CharField())
    navigation_hints = serializers.ListField(child=serializers.DictField())


class VotersSummarySerializer(serializers.Serializer):
    generated_at = serializers.DateTimeField()
    total_citizens = serializers.IntegerField()
    disabled_citizens = serializers.IntegerField()
    deceased_citizens = serializers.IntegerField()
    eligible_mvp_citizens = serializers.IntegerField()
    enrolled_biometric_citizens = serializers.IntegerField()
    total_materialized_voters = serializers.IntegerField()


class VoterTtsRequestSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=500, trim_whitespace=True)
    lang = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], default="ur")
