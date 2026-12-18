from django.urls import include, path
from rest_framework.routers import SimpleRouter

from voters.views import (
    BiometricCredentialViewSet,
    BiometricRegistrationOptionsView,
    BiometricRegistrationVerifyView,
    BlockSerialAssignmentViewSet,
    ElectionVoterViewSet,
    NadraCitizenViewSet,
    PreVotingGuidanceView,
    VoterAuthOptionsView,
    VoterAuthVerifyView,
    VoterSessionLogoutView,
    VoterSessionMeView,
    VotersSummaryView,
    VoterTtsAudioView,
)

app_name = "voters"

router = SimpleRouter()
router.register("citizens", NadraCitizenViewSet, basename="nadra-citizen")
router.register("block-serials", BlockSerialAssignmentViewSet, basename="block-serial-assignment")
router.register("election-voters", ElectionVoterViewSet, basename="election-voter")
router.register("credentials", BiometricCredentialViewSet, basename="biometric-credential")

urlpatterns = [
    path("summary/", VotersSummaryView.as_view(), name="voters-summary"),
    path("auth/guidance/", PreVotingGuidanceView.as_view(), name="voter-auth-guidance"),
    path("auth/tts/", VoterTtsAudioView.as_view(), name="voter-auth-tts"),
    path("auth/options/", VoterAuthOptionsView.as_view(), name="voter-auth-options"),
    path("auth/verify/", VoterAuthVerifyView.as_view(), name="voter-auth-verify"),
    path("session/me/", VoterSessionMeView.as_view(), name="voter-session-me"),
    path("session/logout/", VoterSessionLogoutView.as_view(), name="voter-session-logout"),
    path(
        "biometrics/register/options/",
        BiometricRegistrationOptionsView.as_view(),
        name="biometric-register-options",
    ),
    path(
        "biometrics/register/verify/",
        BiometricRegistrationVerifyView.as_view(),
        name="biometric-register-verify",
    ),
    path("", include(router.urls)),
]
