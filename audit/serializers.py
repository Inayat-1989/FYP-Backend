from rest_framework import serializers

from audit.models import AuditEvent


class AuditEventSerializer(serializers.ModelSerializer):
    """Read-only serializer for immutable AuditEvent records."""

    actor_username = serializers.CharField(source="actor.username", read_only=True, default=None)

    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "actor",
            "actor_username",
            "actor_role",
            "action",
            "resource_type",
            "resource_id",
            "reason",
            "ip_address",
            "user_agent",
            "metadata",
            "occurred_at",
        ]
        read_only_fields = fields
