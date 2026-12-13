from django.urls import path

from . import views

app_name = "frontoffice"

urlpatterns = [
    path("", views.home, name="home"),
    path("commune/", views.recherche_commune, name="recherche_commune"),
    path("commune/autocomplete/", views.commune_autocomplete, name="commune_autocomplete"),
    path("reseau/", views.recherche_reseau, name="recherche_reseau"),
    path("prelevement/<str:referenceprel>/", views.prelevement_detail, name="prelevement_detail"),
    path("graphique/<str:inseecommune>/<str:cdparametre>/", views.graphique_parametre, name="graphique_parametre"),
]
