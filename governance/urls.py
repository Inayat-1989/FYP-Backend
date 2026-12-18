from django.urls import include, path
from rest_framework.routers import SimpleRouter

from governance.views import ChangeApprovalRequestViewSet, GovernanceSummaryView

router = SimpleRouter()
router.register("approvals", ChangeApprovalRequestViewSet, basename="approval-request")

urlpatterns = [
    path("summary/", GovernanceSummaryView.as_view(), name="governance-summary"),
    path("", include(router.urls)),
]
