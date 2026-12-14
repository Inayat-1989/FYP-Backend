from django.urls import include, path
from rest_framework.routers import SimpleRouter

from audit.views import AuditEventViewSet

app_name = "audit"

router = SimpleRouter()
router.register("events", AuditEventViewSet, basename="audit-event")

urlpatterns = [
    path("", include(router.urls)),
]
