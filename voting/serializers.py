from rest_framework import serializers

from candidates.models import ElectionCandidate
from constituencies.models import ElectionConstituency
from core.enums import AssemblyType
from voters.models import ParticipationStage
from voting.models import AnonymousBallot


class VoterParticipationProgressRequestSerializer(serializers.Serializer):
    assembly_type = serializers.ChoiceField(choices=AssemblyType.choices)
    stage = serializers.ChoiceField(choices=[ParticipationStage.DRAFT, ParticipationStage.CONFIRMED])


class VoterParticipationProgressResponseSerializer(serializers.Serializer):
    assembly_type = serializers.CharField()
    stage = serializers.CharField(allow_null=True)
    na_participation_stage = serializers.CharField(allow_null=True)
    pa_participation_stage = serializers.CharField(allow_null=True)


class BallotAuthorizationRequestSerializer(serializers.Serializer):
    assembly_type = serializers.ChoiceField(choices=AssemblyType.choices)
    blinded_token_hex = serializers.CharField(min_length=16, max_length=2048)


class BallotAuthorizationResponseSerializer(serializers.Serializer):
    assembly_type = serializers.CharField()
    election_constituency = serializers.UUIDField()
    blinded_signature_hex = serializers.CharField()
    key_fingerprint_sha256 = serializers.CharField()


class AnonymousBallotCastRequestSerializer(serializers.Serializer):
    election_constituency = serializers.PrimaryKeyRelatedField(queryset=ElectionConstituency.objects.all())
    election_candidate = serializers.PrimaryKeyRelatedField(queryset=ElectionCandidate.objects.all())
    token_hex = serializers.CharField(min_length=32, max_length=512)
    unblinded_signature_hex = serializers.CharField(min_length=16, max_length=2048)


class AnonymousBallotReceiptSerializer(serializers.ModelSerializer):
    constituency_code = serializers.CharField(source="election_constituency.constituency.code", read_only=True)

    class Meta:
        model = AnonymousBallot
        fields = ["id", "receipt_code", "assembly_type", "constituency_code", "cast_at"]
        read_only_fields = fields
