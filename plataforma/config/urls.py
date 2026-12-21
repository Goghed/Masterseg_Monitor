from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "E-Monitor"
admin.site.site_title = "E-Monitor"
admin.site.index_title = "Cadastros"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("monitor.urls")),
]
