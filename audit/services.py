from typing import Any

from .models import AuditEvent


def record_audit_event(
    *,
    action: str,
    resource_type: str,
    resource_id: str = "",
    actor: Any = None,
    reason: str = "",
    ip_address: str | None = None,
    user_agent: str = "",
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    """Create an immutable AuditEvent record."""
    actor_role = getattr(actor, "role", "") if actor is not None else ""
    return AuditEvent.objects.create(
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        actor_role=actor_role,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id or ""),
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata=metadata or {},
    )
