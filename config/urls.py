from django.contrib import admin
from django.urls import include, path, reverse_lazy
from django.views.generic import RedirectView

urlpatterns = [
    # La connexion à l'admin Django passe par la page du back office, qui
    # limite les tentatives (anti force brute).
    path('admin/login/', RedirectView.as_view(url=reverse_lazy('backoffice:login'), query_string=True)),
    path('admin/', admin.site.urls),
    path('backoffice/', include('apps.backoffice.urls', namespace='backoffice')),
    path('', include('apps.frontoffice.urls', namespace='frontoffice')),
]
