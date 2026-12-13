from django.contrib.auth import views as auth_views
from django.urls import path

from . import views
from .auth import ThrottledLoginView

app_name = "backoffice"

urlpatterns = [
    path("login/", ThrottledLoginView.as_view(template_name="backoffice/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", views.dashboard, name="dashboard"),
    path("import/", views.import_view, name="import"),
    path("import/<int:year>/", views.import_run, name="import_run"),
    path("import/<int:year>/udi_com/", views.import_udi_com_diff, name="import_udi_com_diff"),
    path("import/<int:year>/udi_com/apply/", views.import_udi_com_apply, name="import_udi_com_apply"),
    path("import/<int:year>/udi_com/apply-all/", views.import_udi_com_apply_all, name="import_udi_com_apply_all"),
    path("datagouv/", views.datagouv_view, name="datagouv"),
    path("datagouv/lancer/", views.datagouv_start, name="datagouv_start"),
    path("datagouv/suivi/", views.datagouv_status, name="datagouv_status"),
    path("datagouv/annuler/", views.datagouv_cancel, name="datagouv_cancel"),
    path("datagouv/acquitter/", views.datagouv_acknowledge, name="datagouv_acknowledge"),
    path("purge/", views.purge_view, name="purge"),
    path("purge/<int:year>/", views.purge_run, name="purge_run"),
    path("data/<str:table_key>/", views.table_view, name="table"),
]
