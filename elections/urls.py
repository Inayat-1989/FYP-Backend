from django.urls import include, path
from rest_framework.routers import SimpleRouter

from elections.views import ElectionEventViewSet, ElectionsSummaryView, ElectionViewSet

app_name = "elections"

router = SimpleRouter()
router.register("events", ElectionEventViewSet, basename="election-event")
router.register("", ElectionViewSet, basename="election")

urlpatterns = [
    path("summary/", ElectionsSummaryView.as_view(), name="elections-summary"),
    path("", include(router.urls)),
]
