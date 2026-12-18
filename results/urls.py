from django.urls import path

from results.views import (
    ComputeElectionResultsView,
    ElectionConservationAuditView,
    ElectionResultsDetailView,
    LiveTurnoutSummaryView,
)

app_name = "results"

urlpatterns = [
    path("turnout/", LiveTurnoutSummaryView.as_view(), name="live-turnout-summary"),
    path(
        "elections/<uuid:election_id>/compute/",
        ComputeElectionResultsView.as_view(),
        name="compute-election-results",
    ),
    path(
        "elections/<uuid:election_id>/conservation/",
        ElectionConservationAuditView.as_view(),
        name="election-conservation-audit",
    ),
    path("elections/<uuid:election_id>/", ElectionResultsDetailView.as_view(), name="election-results-detail"),
]
