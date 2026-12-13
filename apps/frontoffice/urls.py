from django.urls import path

from . import views

app_name = "frontoffice"

urlpatterns = [
    path("", views.home, name="home"),
    path("commune/", views.recherche_commune, name="recherche_commune"),
    path("commune/autocomplete/", views.commune_autocomplete, name="commune_autocomplete"),
    path("reseau/", views.recherche_reseau, name="recherche_reseau"),
    path("parametre/", views.recherche_parametre, name="recherche_parametre"),
    path("parametre/autocomplete/", views.parametre_autocomplete, name="parametre_autocomplete"),
    path("parametre/carte/", views.parametre_carte, name="parametre_carte"),
    path("indicateurs/", views.indicateurs, name="indicateurs"),
    path("prelevement/<str:referenceprel>/", views.prelevement_detail, name="prelevement_detail"),
    path("graphique/<str:inseecommune>/<str:cdparametre>/", views.graphique_parametre, name="graphique_parametre"),
    path("graphique/<str:inseecommune>/<str:cdparametre>/csv/", views.graphique_parametre_csv,
         name="graphique_parametre_csv"),
]
