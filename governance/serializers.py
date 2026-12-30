from rest_framework import serializers

from governance.models import ApprovalRequestType, ChangeApprovalRequest


class ChangeApprovalRequestSerializer(serializers.ModelSerializer):
    requested_by_username = serializers.CharField(source="requested_by.username", read_only=True)
    requested_by_role = serializers.CharField(source="requested_by.role", read_only=True)
    reviewed_by_username = serializers.CharField(source="reviewed_by.username", read_only=True, default=None)
    safe_proposed_payload = serializers.SerializerMethodField()

    class Meta:
        model = ChangeApprovalRequest
        fields = [
            "id",
            "request_type",
            "target_model",
            "target_id",
            "target_label",
            "safe_proposed_payload",
            "before_snapshot",
            "reason",
            "status",
            "requested_by",
            "requested_by_username",
            "requested_by_role",
            "reviewed_by",
            "reviewed_by_username",
            "review_note",
            "reviewed_at",
            "executed_result",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_safe_proposed_payload(self, obj: ChangeApprovalRequest) -> dict:
        payload = dict(obj.proposed_payload or {})
        payload.pop("_cnic_encrypted", None)
        sanitized: dict = {}
        for key, value in payload.items():
            if isinstance(value, dict) and "_staged_upload_path" in value:
                sanitized[key] = {"filename": value.get("filename", "")}
            else:
                sanitized[key] = value
        return sanitized


class ChangeApprovalSubmitSerializer(serializers.Serializer):
    request_type = serializers.ChoiceField(choices=ApprovalRequestType.choices)
    target_model = serializers.CharField(max_length=64)
    target_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    target_label = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    proposed_payload = serializers.DictField(required=False, default=dict)
    reason = serializers.CharField(min_length=3, max_length=1000)


class ApprovalDecisionSerializer(serializers.Serializer):
    review_note = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)


class SoftDeleteReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=3, max_length=1000)


class SoftDeleteResultSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    model = serializers.CharField()
    is_deleted = serializers.BooleanField()
    deletion_reason = serializers.CharField()


class GovernanceSummarySerializer(serializers.Serializer):
    total_requests = serializers.IntegerField()
    pending_count = serializers.IntegerField()
    approved_count = serializers.IntegerField()
    rejected_count = serializers.IntegerField()
    withdrawn_count = serializers.IntegerField()
    pending_by_type = serializers.DictField(child=serializers.IntegerField())


class PendingApprovalAcceptedSerializer(serializers.Serializer):
    pending_approval = serializers.BooleanField(default=True)
    message = serializers.CharField()
    approval_request = ChangeApprovalRequestSerializer()
