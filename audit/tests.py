import pytest
from django.core.exceptions import PermissionDenied

from audit.models import AuditEvent
from audit.services import record_audit_event


@pytest.mark.django_db
def test_audit_event_is_append_only():
    event = record_audit_event(
        action="ELECTION_CREATED",
        resource_type="Election",
        resource_id="test-uuid",
        reason="Initial test",
    )
    assert AuditEvent.objects.filter(id=event.id).exists()

    event.reason = "Tampered"
    with pytest.raises(PermissionDenied):
        event.save()

    with pytest.raises(PermissionDenied):
        event.delete()

    with pytest.raises(PermissionDenied):
        AuditEvent.objects.filter(id=event.id).delete()

    with pytest.raises(PermissionDenied):
        AuditEvent.objects.filter(id=event.id).update(reason="Bulk tampered")
