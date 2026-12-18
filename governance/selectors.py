from django.db.models import Count, QuerySet

from governance.models import ApprovalStatus, ChangeApprovalRequest


def get_approval_requests_queryset() -> QuerySet[ChangeApprovalRequest]:
    return ChangeApprovalRequest.objects.select_related("requested_by", "reviewed_by").order_by("-created_at")


def get_governance_summary() -> dict[str, int | dict[str, int]]:
    counts = dict(
        ChangeApprovalRequest.objects.values("status")
        .annotate(c=Count("id"))
        .values_list("status", "c"),
    )
    by_type = dict(
        ChangeApprovalRequest.objects.filter(status=ApprovalStatus.PENDING)
        .values("request_type")
        .annotate(c=Count("id"))
        .values_list("request_type", "c"),
    )
    return {
        "total_requests": sum(counts.values()),
        "pending_count": counts.get(ApprovalStatus.PENDING, 0),
        "approved_count": counts.get(ApprovalStatus.APPROVED, 0),
        "rejected_count": counts.get(ApprovalStatus.REJECTED, 0),
        "withdrawn_count": counts.get(ApprovalStatus.WITHDRAWN, 0),
        "pending_by_type": by_type,
    }
