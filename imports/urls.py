from django.urls import include, path
from rest_framework.routers import SimpleRouter

from imports.views import DataImportUploadView, DataImportViewSet, ImportsSummaryView

app_name = "imports"

router = SimpleRouter()
router.register("", DataImportViewSet, basename="data-import")

urlpatterns = [
    path("summary/", ImportsSummaryView.as_view(), name="imports-summary"),
    path("upload/", DataImportUploadView.as_view(), name="imports-upload"),
    path("", include(router.urls)),
]
