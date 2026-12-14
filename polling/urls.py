from django.urls import include, path
from rest_framework.routers import SimpleRouter

from polling.views import (
    ElectionPollingStationViewSet,
    PollingStationConstituencyViewSet,
    PollingStationSerialRangeViewSet,
    PollingStationViewSet,
)

app_name = "polling"

router = SimpleRouter()
router.register("election-stations", ElectionPollingStationViewSet, basename="election-polling-station")
router.register("station-constituencies", PollingStationConstituencyViewSet, basename="polling-station-constituency")
router.register("serial-ranges", PollingStationSerialRangeViewSet, basename="polling-serial-range")
router.register("", PollingStationViewSet, basename="polling-station")

urlpatterns = [
    path("", include(router.urls)),
]
