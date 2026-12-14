from django.urls import path

from voting.views import AnonymousBallotCastView, BallotAuthorizationView, VoterBallotsOverviewView

app_name = "voting"

urlpatterns = [
    path("ballots/me/", VoterBallotsOverviewView.as_view(), name="voter-ballots-me"),
    path("authorizations/", BallotAuthorizationView.as_view(), name="ballot-authorizations"),
    path("ballots/", AnonymousBallotCastView.as_view(), name="anonymous-ballot-cast"),
]
