from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from two_factor.urls import urlpatterns as tf_urls

from .npda.views import *
from .npda.views.npda_users import RCPCHLoginView

# Custom error pages
handler400 = "project.npda.views.error_400"
handler403 = "project.npda.views.error_403"
handler404 = "project.npda.views.error_404"
handler500 = "project.npda.views.error_500"

# OVERRIDE TWO_FACTOR LOGIN URL TO CAPTCHA LOGIN
for item in tf_urls:
    if isinstance(item, list):
        for url_pattern in item:
            if vars(url_pattern).get("name") == "login":
                url_pattern.callback = RCPCHLoginView.as_view()
        break

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include(tf_urls)),
    path("", include("project.npda.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.ENABLE_SILK:
    urlpatterns.insert(0, path("silk/", include("silk.urls", namespace="silk")))
