from django.urls import include, path
from rest_framework.routers import SimpleRouter

from candidates.views import (
    CandidateViewSet,
    ElectionCandidateViewSet,
    ElectoralSymbolViewSet,
    PoliticalPartyViewSet,
)

app_name = "candidates"

router = SimpleRouter()
router.register("parties", PoliticalPartyViewSet, basename="political-party")
router.register("symbols", ElectoralSymbolViewSet, basename="electoral-symbol")
router.register("nominations", ElectionCandidateViewSet, basename="election-candidate")
router.register("", CandidateViewSet, basename="candidate")

urlpatterns = [
    path("", include(router.urls)),
]
