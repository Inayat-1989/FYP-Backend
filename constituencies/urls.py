from django.urls import include, path
from rest_framework.routers import SimpleRouter

from constituencies.views import (
    BlockCodeViewSet,
    ConstituencyViewSet,
    ElectionBlockMappingViewSet,
    ElectionConstituencyViewSet,
)

app_name = "constituencies"

router = SimpleRouter()
router.register("blocks", BlockCodeViewSet, basename="block-code")
router.register("election-constituencies", ElectionConstituencyViewSet, basename="election-constituency")
router.register("block-mappings", ElectionBlockMappingViewSet, basename="election-block-mapping")
router.register("", ConstituencyViewSet, basename="constituency")

urlpatterns = [
    path("", include(router.urls)),
]
