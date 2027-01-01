"""Experimental routes mounted only by the synthetic test harness."""

from django.urls import path

from .views import PatientViewSet, VisitViewSet

app_name = "api"
collection = {"get": "list", "post": "create"}
detail = {"get": "retrieve", "patch": "partial_update", "put": "update"}
urlpatterns = [
    path("patients/", PatientViewSet.as_view(collection), name="api_patient_list"),
    path(
        "patients/<str:identifier>/",
        PatientViewSet.as_view(detail),
        name="api_patient_detail",
    ),
    path(
        "patients/<str:identifier>/visits/",
        VisitViewSet.as_view(collection),
        name="api_patient_visits",
    ),
    path(
        "patients/<str:identifier>/visits/<int:pk>/",
        VisitViewSet.as_view(detail),
        name="api_patient_visit_detail",
    ),
]
