from django.urls import include, path

urlpatterns = [path("api/v1/<slug:period>/", include("project.npda.api.urls"))]
