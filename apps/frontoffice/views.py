import csv
import json
from functools import lru_cache
from collections import Counter
from urllib.parse import parse_qs, urlencode, urlsplit

from django.http import Http404, HttpResponse, JsonResponse
from django.contrib.staticfiles import finders
from django.shortcuts import render
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme

from apps.waterdata import purge as purge_mod
from apps.waterdata import query
from apps.waterdata.fiches_parametres import fiche_parametre


# --- Lien « Retour » -----------------------------------------------------
# Les listes transmettent leur adresse complète (recherche + filtres) au
# détail via ?retour=..., le détail la transmet au graphique, etc. L'adresse
# est contrôlée : chemin relatif du site, vers une page de résultats ou de
# détail uniquement (pas de redirection ouverte vers un autre site).

_RETOUR_PAGES = {
    "recherche_commune": "Retour à la liste des prélèvements",
    "recherche_reseau": "Retour à la liste des prélèvements",
    "recherche_parametre": "Retour à la liste des analyses",
    "prelevement_detail": "Retour au prélèvement",
}


def _retour(request):
    """Renvoie {"url", "label"} si ?retour= est une adresse interne autorisée."""
    url = request.GET.get("retour", "")
    if (not url or len(url) > 2000 or not url.startswith("/") or url.startswith("//")
            or "\\" in url
            or not url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()})):
        return None
    parts = urlsplit(url)
    try:
        match = resolve(parts.path)
    except Resolver404:
        return None
    if match.namespace != "frontoffice" or match.url_name not in _RETOUR_PAGES:
        return None
    label = _RETOUR_PAGES[match.url_name]
    q = parse_qs(parts.query).get("q", [""])[0]
    if q and match.url_name != "prelevement_detail":
        label += f" « {q[:40]} »"
    return {"url": url, "label": label}


def _with_anchor(url, anchor):
    return url.split("#", 1)[0] + "#" + anchor


def _resolve_year(request, years):
    requested = request.GET.get("annee")
    if requested and requested.isdigit() and int(requested) in years:
        return int(requested)
    return years[0] if years else None


# Paramètres mis en avant sur l'accueil (tuiles « tableau périodique ») :
# code SISE-Eaux, symbole (avec indice éventuel) et seuil réglementaire.
PARAMETRES_ACCUEIL = [
    {"code": "1340", "symbole": "NO", "indice": "3", "info": "Nitrates · ≤ 50 mg/L"},
    {"code": "1302", "symbole": "pH", "indice": "", "info": "Réf. 6,5 à 9", "accent": True},
    {"code": "1382", "symbole": "Pb", "indice": "", "info": "Plomb · ≤ 10 µg/L"},
    {"code": "1369", "symbole": "As", "indice": "", "info": "Arsenic · ≤ 10 µg/L"},
    {"code": "8847", "symbole": "PFAS", "indice": "", "info": "Somme 20 · ≤ 0,1 µg/L"},
    {"code": "1449", "symbole": "E.coli", "indice": "", "info": "0 / 100 mL"},
]


def home(request):
    years = purge_mod.list_years_in_db()
    year = _resolve_year(request, years)
    return render(request, "frontoffice/home.html", {
        "years": years, "year": year,
        "kpi": query.dashboard_kpis() if years else None,
        "parametres": PARAMETRES_ACCUEIL,
    })


@lru_cache(maxsize=1)
def noms_departements():
    """Code département (« 079 ») -> nom, depuis le fond de carte Etalab."""
    chemin = finders.find("frontoffice/departements.json")
    if not chemin:
        return {}
    with open(chemin, encoding="utf-8") as f:
        return {d["code"]: d["nom"] for d in json.load(f).get("departements", [])}


def indicateurs(request):
    years = purge_mod.list_years_in_db()
    annee = request.GET.get("annee", "")
    annee = int(annee) if annee.isdigit() and int(annee) in years else None
    nature = request.GET.get("nature", "")
    if nature not in query.INDICATEUR_NATURES:
        nature = ""
    data = query.indicateurs(annee, nature) if years else None
    if data:
        noms = noms_departements()
        for d in data["departements"]:
            d["nom"] = noms.get(d["cddept"], "")
        taux_max = max([d["taux"] or 0 for d in data["departements"]] or [0]) or 1
        for d in data["departements"]:
            d["barre"] = round(100 * (d["taux"] or 0) / taux_max)
        part_max = max([p["part"] or 0 for p in data["parametres"]] or [0]) or 1
        for p in data["parametres"]:
            p["barre"] = round(100 * (p["part"] or 0) / part_max)
        annee_max = max([a["taux"] or 0 for a in data["par_annee"]] or [0]) or 1
        for a in data["par_annee"]:
            a["barre_bacterio"] = round(100 * (a["taux_bacterio"] or 0) / annee_max)
            a["barre_chimique"] = round(100 * (a["taux_chimique"] or 0) / annee_max)
    return render(request, "frontoffice/indicateurs.html", {
        "years": years, "annee": annee, "nature": nature,
        "natures": [(k, v[0]) for k, v in query.INDICATEUR_NATURES.items()],
        "nature_libelle": query.INDICATEUR_NATURES[nature][0],
        "minimums": query.INDICATEUR_MIN,
        "data": data,
    })


def commune_autocomplete(request):
    q = request.GET.get("q", "").strip()[:100]
    if len(q) < 2:
        return JsonResponse({"results": []})
    return JsonResponse({"results": query.autocomplete_communes(q)})


_COMMUNE_LIST_LIMIT = 500

AIDE_COMMUNE = (
    "Saisissez le nom de la commune (les suggestions apparaissent dès 2 lettres) "
    "ou son code Insee à 5 caractères — à ne pas confondre avec le code postal. "
    "Si plusieurs communes portent le même nom, vous pourrez choisir la vôtre."
)
EXEMPLES_COMMUNE = [
    {"q": "Toulouse", "label": "Toulouse", "detail": "Recherche par nom"},
    {"q": "saint-malo", "label": "saint-malo", "detail": "Majuscules ou minuscules, indifférent"},
    {"q": "33063", "label": "33063", "detail": "Code Insee de Bordeaux"},
    {"q": "2A004", "label": "2A004", "detail": "Code Insee d'Ajaccio (Corse : 2A / 2B)"},
]
AIDE_RESEAU = (
    "Saisissez au moins 3 caractères : un code réseau (UDI, 9 chiffres), le nom d'une unité "
    "de gestion ou celui de l'exploitant. Une partie du nom suffit. La recherche porte sur "
    "toutes les années disponibles : affinez ensuite avec les filtres."
)
EXEMPLES_RESEAU = [
    {"q": "079000189", "label": "079000189", "detail": "Code réseau (UDI)"},
    {"q": "SERTAD", "label": "SERTAD", "detail": "Unité de gestion"},
    {"q": "SAUR", "label": "SAUR", "detail": "Exploitant (distributeur)"},
    {"q": "Grand Lyon", "label": "Grand Lyon", "detail": "Partie du nom de l'exploitant"},
]


def _conformite_badge(r):
    """(couleur Bootstrap, libellé) d'après les codes officiels de conformité."""
    limites = (r.get("plvconformitebacterio"), r.get("plvconformitechimique"))
    references = (r.get("plvconformitereferencebact"), r.get("plvconformitereferencechim"))
    if "N" in limites:
        return ("danger", "Non conforme")
    if "D" in limites:
        return ("warning", "Dérogation")
    if all(c in ("C", "S") for c in limites):
        if "N" in references:
            return ("info", "Conforme, réf. dépassée")
        return ("success", "Conforme")
    return ("secondary", "Non renseigné")


def _lire_filtres(request, facets):
    """Filtres de la liste des prélèvements, validés contre les valeurs
    réellement disponibles (jamais de valeur libre transmise au SQL)."""
    annees = {f["annee"] for f in facets["annees"]}
    depts = {f["cddept"] for f in facets.get("departements", [])}
    reseaux = {f["cdreseau"] for f in facets["reseaux"]}
    annee = request.GET.get("annee", "")
    cddept = request.GET.get("cddept", "")
    reseau = request.GET.get("reseau", "")
    conformite = request.GET.get("conformite", "")
    ordre = "asc" if request.GET.get("ordre") == "asc" else "desc"
    return {
        "annee": int(annee) if annee.isdigit() and int(annee) in annees else None,
        "cddept": cddept if cddept in depts else None,
        "reseau": reseau if reseau in reseaux else None,
        "conformite": conformite if conformite in query.CONFORMITE_FILTRES else None,
    }, ordre


def _contexte_filtres(facets, filtres, ordre, resultats, nb_total, nb_filtres):
    """Variables communes aux pages de résultats (barre de filtres)."""
    reseaux_options = facets["reseaux"][:query.RESEAU_FACET_LIMIT]
    if filtres.get("reseau") and all(r["cdreseau"] != filtres["reseau"] for r in reseaux_options):
        reseaux_options = reseaux_options + [r for r in facets["reseaux"] if r["cdreseau"] == filtres["reseau"]]
    for r in resultats:
        r["conformite"] = _conformite_badge(r)
    return {
        "facets": facets, "filtres": filtres, "ordre": ordre,
        "filtres_actifs": any(filtres.values()),
        "conformite_choix": [(k, v[0]) for k, v in query.CONFORMITE_FILTRES.items()],
        "reseaux_options": reseaux_options,
        "reseaux_tronques": len(facets["reseaux"]) > query.RESEAU_FACET_LIMIT,
        "nb_filtres": nb_filtres,
        "liste_tronquee": nb_filtres > len(resultats),
    }


def recherche_commune(request):
    q = request.GET.get("q", "").strip()[:100]
    resultats = []
    stats = None
    commune_label = ""
    homonymes = []
    contexte_filtres = {}
    if q:
        udi_rows = query.search_udi_com(q)
        by_insee = {}
        for row in udi_rows:
            by_insee.setdefault(row["inseecommune"], row["nomcommune"])
        if len(by_insee) > 1:
            # Communes homonymes : on fait choisir plutôt que de mélanger
            # les prélèvements de communes différentes.
            homonymes = [
                {"inseecommune": code, "nomcommune": nom, "cddept": code[:2]}
                for code, nom in sorted(by_insee.items())
            ]
        elif by_insee:
            insee_codes = list(by_insee)
            cdreseaux = sorted({row["cdreseau"] for row in udi_rows})
            commune_label = f"{next(iter(by_insee.values()))} ({insee_codes[0]})"
            # Pas de filtre année ici : on agrège tout l'historique disponible.
            # Les compteurs sont calculés en SQL sur la totalité des
            # prélèvements ; seule la liste affichée est limitée.
            stats = query.stats_plv_by_reseaux(cdreseaux, insee_codes=insee_codes)
            facets = query.facets_plv_by_reseaux(cdreseaux, insee_codes=insee_codes)
            filtres, ordre = _lire_filtres(request, facets)
            resultats = query.search_plv_by_reseaux(
                cdreseaux, insee_codes=insee_codes, limit=_COMMUNE_LIST_LIMIT,
                filtres=filtres, ordre=ordre,
            )
            nb_filtres = (query.count_plv_by_reseaux(cdreseaux, insee_codes, filtres)
                          if any(filtres.values()) else stats["nb_prelevements"])
            contexte_filtres = _contexte_filtres(facets, filtres, ordre, resultats,
                                                 stats["nb_prelevements"], nb_filtres)
    historique_entry = None
    if commune_label:
        # On mémorise le code Insee (sans ambiguïté), affiché avec le nom.
        historique_entry = {"q": insee_codes[0], "label": commune_label}
    return render(request, "frontoffice/recherche_commune.html", {
        "q": q, "resultats": resultats, "stats": stats, "commune_label": commune_label,
        "homonymes": homonymes,
        "aide": AIDE_COMMUNE, "exemples": EXEMPLES_COMMUNE, "historique_entry": historique_entry,
        **contexte_filtres,
    })


def recherche_reseau(request):
    q = request.GET.get("q", "").strip()[:100]
    trop_court = bool(q) and len(q) < query.RESEAU_SEARCH_MIN_LENGTH
    resultats, stats, contexte_filtres = [], None, {}
    if q and not trop_court:
        # Tout l'historique est agrégé ; l'année se choisit dans les filtres.
        stats = query.stats_plv_by_reseau_text(q)
        if stats["nb_prelevements"]:
            cddept = request.GET.get("cddept", "")
            facets = query.facets_plv_by_reseau_text(q)
            if cddept in {d["cddept"] for d in facets["departements"]}:
                # Réseaux proposés limités au département choisi (cascade).
                facets["reseaux"] = query.facets_plv_by_reseau_text(q, cddept)["reseaux"]
            filtres, ordre = _lire_filtres(request, facets)
            resultats = query.search_plv_by_reseau_text(
                q, limit=_COMMUNE_LIST_LIMIT, filtres=filtres, ordre=ordre)
            nb_filtres = (query.count_plv_by_reseau_text(q, filtres)
                          if any(filtres.values()) else stats["nb_prelevements"])
            contexte_filtres = _contexte_filtres(facets, filtres, ordre, resultats,
                                                 stats["nb_prelevements"], nb_filtres)
    return render(request, "frontoffice/recherche_reseau.html", {
        "q": q, "resultats": resultats, "stats": stats,
        "trop_court": trop_court, "min_length": query.RESEAU_SEARCH_MIN_LENGTH,
        "aide": AIDE_RESEAU, "exemples": EXEMPLES_RESEAU,
        "historique_entry": {"q": q, "label": q} if stats and stats["nb_prelevements"] else None,
        **contexte_filtres,
    })


AIDE_PARAMETRE = (
    "Saisissez le nom d'un paramètre analysé (les suggestions apparaissent dès 2 lettres), "
    "son sigle (NO3, PB…) ou son code. Accents et majuscules sont facultatifs. Affinez "
    "ensuite par année, département ou dépassement des seuils de qualité."
)
EXEMPLES_PARAMETRE = [
    {"q": "1340", "label": "Nitrates", "detail": "Limite de qualité : 50 mg/L"},
    {"q": "6276", "label": "Total des pesticides", "detail": "Limite de qualité : 0,5 µg/L"},
    {"q": "8847", "label": "PFAS", "detail": "Somme de 20 PFAS — limite : 0,1 µg/L"},
    {"q": "PB", "label": "PB", "detail": "Sigle du plomb"},
    {"q": "escherichia", "label": "escherichia", "detail": "Partie du nom (E. coli)"},
    {"q": "pH", "label": "pH", "detail": "Référence de qualité : entre 6,5 et 9"},
]


def parametre_autocomplete(request):
    q = request.GET.get("q", "").strip()[:100]
    if len(q) < 2:
        return JsonResponse({"results": []})
    return JsonResponse({"results": [
        {k: p[k] for k in ("cdparametre", "libelle", "sigle", "unite")}
        for p in query.chercher_parametres(q, limit=10)
    ]})


def _lire_filtres_parametre(request, info):
    """Filtres validés contre les valeurs disponibles pour ce paramètre."""
    annees = {a["annee"] for a in info["annees"]}
    depts = {d["cddept"] for d in info["departements"]}
    choix = _choix_depassement(info)
    annee = request.GET.get("annee", "")
    cddept = request.GET.get("cddept", "")
    depassement = request.GET.get("depassement", "")
    ordre = request.GET.get("ordre", "desc")
    if ordre not in query.PARAMETRE_ORDRES or (ordre == "valeur" and info["qualitatif"]):
        ordre = "desc"
    return {
        "annee": int(annee) if annee.isdigit() and int(annee) in annees else None,
        "cddept": cddept if cddept in depts else None,
        "depassement": depassement if depassement in dict(choix) else None,
    }, ordre


def _choix_depassement(info):
    """Filtres de dépassement pertinents pour le paramètre (seuils connus)."""
    cles = []
    if info["a_limite"]:
        cles.append("limite")
    if info["a_reference"]:
        cles.append("reference")
    if len(cles) == 2:
        cles.append("depassement")
    return [(k, query.DEPASSEMENT_FILTRES[k]) for k in cles]


def _metriques_carte(info):
    """Mesures proposées sur la carte, la plus parlante en premier."""
    metriques = []
    if info["a_limite"]:
        metriques.append({"cle": "pct_limite", "label": "Part des analyses dépassant la limite de qualité",
                          "unite": "%", "pct": True})
    if info["a_reference"]:
        metriques.append({"cle": "pct_reference", "label": "Part des analyses dépassant la référence de qualité",
                          "unite": "%", "pct": True})
    if not info["qualitatif"]:
        metriques.append({"cle": "mediane", "label": "Valeur médiane", "unite": info["unite"], "pct": False})
    metriques.append({"cle": "n", "label": "Nombre d'analyses", "unite": "", "pct": False})
    return metriques


def parametre_carte(request):
    """Données de la carte par département (JSON, chargé à l'ouverture de la carte)."""
    cdparametre = request.GET.get("q", "")[:20]
    info = query.info_parametre(cdparametre) if cdparametre else None
    if info is None:
        raise Http404("Paramètre inconnu")
    annee = request.GET.get("annee", "")
    annee = int(annee) if annee.isdigit() and int(annee) in {a["annee"] for a in info["annees"]} else None
    return JsonResponse({
        "parametre": {"code": info["cdparametre"], "libelle": info["libelle"], "unite": info["unite"]},
        "annee": annee,
        "metriques": _metriques_carte(info),
        "departements": query.carte_parametre(info, annee),
    })


def recherche_parametre(request):
    q = request.GET.get("q", "").strip()[:100]
    parametre, candidats, contexte = None, [], {}
    if q:
        parametre, candidats = query.resoudre_parametre(q)
    if parametre:
        info = query.info_parametre(parametre["cdparametre"])
        filtres, ordre = _lire_filtres_parametre(request, info)
        stats = query.stats_parametre(info, filtres)
        resultats = query.analyses_parametre(info, filtres, ordre)
        # Les indicateurs couvrent déjà l'année et le département choisis ;
        # seul le filtre « dépassement » demande un comptage à part.
        nb_filtres = (query.count_analyses_parametre(info, filtres)
                      if filtres["depassement"] else stats["nb_analyses"])
        ordres = [(k, v) for k, v in query.PARAMETRE_ORDRES.items()
                  if not (k == "valeur" and info["qualitatif"])]
        contexte = {
            "info": info, "stats": stats, "resultats": resultats,
            "fiche": fiche_parametre(info["cdparametre"], info["libelle"], (info["limites"] or [""])[0]),
            "filtres": filtres, "ordre": ordre, "ordres": ordres,
            "filtres_actifs": any(filtres.values()),
            "depassement_choix": _choix_depassement(info),
            "nb_filtres": nb_filtres,
            "liste_tronquee": nb_filtres > len(resultats),
            "graphique_disponible": not info["qualitatif"],
            "carte_ouverte": request.GET.get("carte") == "1",
        }
    return render(request, "frontoffice/recherche_parametre.html", {
        "q": q, "candidats": candidats,
        "aide": AIDE_PARAMETRE, "exemples": EXEMPLES_PARAMETRE,
        "historique_entry": ({"q": parametre["cdparametre"],
                              "label": f"{parametre['libelle']} ({parametre['cdparametre']})"}
                             if parametre else None),
        **contexte,
    })


def prelevement_detail(request, referenceprel):
    plv, results = query.get_prelevement(referenceprel, request.GET.get("reseau", "")[:20])
    if not plv:
        raise Http404("Prélèvement introuvable")
    retour = _retour(request)
    if retour:
        # Revenir sur la ligne du prélèvement consulté dans la liste.
        retour["url"] = _with_anchor(retour["url"], f"plv-{referenceprel}-{plv['cdreseau']}")
    else:
        # Arrivée directe (lien partagé, favori) : retour vers la commune.
        retour = {
            "url": reverse("frontoffice:recherche_commune") + "?" + urlencode({"q": plv["inseecommuneprinc"]}),
            "label": f"Tous les prélèvements de {plv['nomcommuneprinc']}",
        }
    query.evaluer_depassements(results)
    # Paramètres en dépassement en tête du tableau (limites puis références).
    rang = {"limite": 0, "reference": 1}
    results = sorted(results, key=lambda r: rang.get(r["ko"], 2))
    return render(request, "frontoffice/prelevement_detail.html", {
        "plv": plv, "results": results, "referenceprel": referenceprel,
        "ko_limites": [r for r in results if r["ko"] == "limite"],
        "ko_references": [r for r in results if r["ko"] == "reference"],
        # Graphique proposé pour les paramètres quantitatifs mesurés
        # plusieurs fois dans la commune.
        "chart_codes": query.parametres_graphables(plv["inseecommuneprinc"]),
        "retour": retour,
        "conformite": _conformite_badge(plv),
        # Adresse de cette page (avec son propre retour) transmise au graphique.
        "page_courante": request.get_full_path(),
    })


_MAX_OUTLIER_DOTS = 30


def _boxplot_for_js(stats_by_year, year):
    s = stats_by_year.get(year)
    if not s:
        return None
    outliers = s["outliers"]
    return {
        "vmin": s["vmin"], "q1": s["q1"], "median": s["median"], "q3": s["q3"], "vmax": s["vmax"],
        "whiskerLow": s["whisker_low"], "whiskerHigh": s["whisker_high"], "n": s["n"],
        "outliers": outliers[:_MAX_OUTLIER_DOTS],
        "outliersCount": len(outliers),
    }


def _parametre_graphique(cdparametre):
    """Paramètre du catalogue pouvant être tracé (quantitatif), sinon 404."""
    parametre = next((p for p in query.catalogue_parametres() if p["cdparametre"] == cdparametre), None)
    if parametre is None or parametre["qualitatif"]:
        raise Http404("Graphique non disponible pour ce paramètre.")
    return parametre


def _seuils_graphique(serie):
    """Seuils à tracer : limite et référence de qualité en vigueur à la
    dernière mesure (elles peuvent changer avec la réglementation)."""
    seuils = {}
    for cle, colonne, libelle in (("limite", "limitequal", "Limite de qualité"),
                                  ("reference", "refqual", "Référence de qualité")):
        textes = [r[colonne] for r in serie if r[colonne]]
        if not textes:
            continue
        bornes = query.bornes_seuil(textes[-1])
        if bornes["min"] is None and bornes["max"] is None:
            continue
        seuils[cle] = {"libelle": libelle, "texte": textes[-1], **bornes,
                       "a_change": len(Counter(textes)) > 1}
    return seuils


def _distribution(cdparametre, inseecommune, cddept, annees):
    """Boîtes à moustaches par année : commune / département / France."""
    boxplot_data, boxplot_table_rows = [], []
    if len(annees) <= 1:
        return boxplot_data, boxplot_table_rows
    by_year_commune = {s["annee"]: s for s in query.get_parametre_boxplot_cached(cdparametre, "commune", inseecommune)}
    by_year_dept = (
        {s["annee"]: s for s in query.get_parametre_boxplot_cached(cdparametre, "departement", cddept)}
        if cddept else {}
    )
    by_year_national = {s["annee"]: s for s in query.get_parametre_boxplot_cached(cdparametre, "national")}
    scope_labels = [("commune", "Commune"), ("departement", f"Département {cddept or ''}".strip()),
                    ("national", "France entière")]
    for annee in annees:
        boxplot_data.append({
            "annee": annee,
            "commune": _boxplot_for_js(by_year_commune, annee),
            "departement": _boxplot_for_js(by_year_dept, annee),
            "national": _boxplot_for_js(by_year_national, annee),
        })
        for scope_key, scope_label in scope_labels:
            b = boxplot_data[-1][scope_key]
            if b:
                boxplot_table_rows.append({"annee": annee, "scope_label": scope_label, **b})
    return boxplot_data, boxplot_table_rows


def graphique_parametre(request, inseecommune, cdparametre):
    parametre = _parametre_graphique(cdparametre)
    label = parametre["libelle"]
    serie = query.evaluer_depassements(query.get_parametre_serie(inseecommune, cdparametre))
    commune_label = serie[0]["nomcommuneprinc"] if serie else inseecommune
    unite = serie[0]["cdunitereferencesiseeaux"] if serie else parametre["unite"]
    cddept = serie[0]["cddept"] if serie else None
    chart_data = [
        {"date": r["dateprel"].isoformat(), "value": r["valtraduite"], "ko": r["ko"]}
        for r in serie if r["dateprel"] is not None
    ]
    seuils = _seuils_graphique(serie)
    annees_disponibles = sorted({r["dateprel"].year for r in serie if r["dateprel"]})
    boxplot_data, boxplot_table_rows = _distribution(cdparametre, inseecommune, cddept, annees_disponibles)

    retour = _retour(request) or {
        "url": reverse("frontoffice:recherche_commune") + "?" + urlencode({"q": inseecommune}),
        "label": f"Tous les prélèvements de {commune_label}",
    }
    url_csv = reverse("frontoffice:graphique_parametre_csv", args=[inseecommune, cdparametre])
    return render(request, "frontoffice/graphique.html", {
        "retour": retour,
        "label": label,
        "parametre": parametre,
        "fiche": fiche_parametre(parametre["cdparametre"], parametre["libelle"],
                                 next((r["limitequal"] for r in reversed(serie) if r["limitequal"]), "")),
        "inseecommune": inseecommune,
        "commune_label": commune_label,
        "cddept": cddept,
        "serie": serie,
        "unite": unite,
        "chart_data": chart_data,
        "seuils": seuils,
        "nb_ko": {k: sum(1 for r in serie if r["ko"] == k) for k in ("limite", "reference")},
        "boxplot_data": boxplot_data,
        "boxplot_table_rows": boxplot_table_rows,
        "url_csv": url_csv,
        "url_csv_distribution": url_csv + "?donnees=distribution",
        "page_courante": request.get_full_path(),
    })


def _cellule_csv(valeur):
    """Texte sans risque à l'ouverture dans un tableur : une cellule qui
    commence par = + - @ serait interprétée comme une formule."""
    if valeur is None:
        return ""
    texte = str(valeur)
    return "'" + texte if texte[:1] in ("=", "+", "-", "@", "\t", "\r") else texte


def _nombre_csv(valeur):
    """Nombre au format français (virgule décimale) pour Excel / LibreOffice."""
    if valeur is None:
        return ""
    return f"{valeur:g}".replace(".", ",") if isinstance(valeur, float) else str(valeur)


def graphique_parametre_csv(request, inseecommune, cdparametre):
    """Export CSV (séparateur « ; », UTF-8 avec BOM, virgule décimale) des
    mesures du graphique, ou de la distribution annuelle (?donnees=distribution)."""
    parametre = _parametre_graphique(cdparametre)
    serie = query.evaluer_depassements(query.get_parametre_serie(inseecommune, cdparametre))
    if not serie:
        raise Http404("Aucune mesure pour ce paramètre dans cette commune.")
    distribution = request.GET.get("donnees") == "distribution"
    nom = f"qualite-eau_{inseecommune}_{cdparametre}{'_distribution' if distribution else ''}.csv"
    nom = "".join(c for c in nom if c.isalnum() or c in "._-")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{nom}"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";", lineterminator="\r\n")
    if distribution:
        annees = sorted({r["dateprel"].year for r in serie if r["dateprel"]})
        _, lignes = _distribution(cdparametre, inseecommune, serie[0]["cddept"], annees)
        writer.writerow(["annee", "echelle", "parametre", "code_parametre", "unite", "minimum", "q1",
                         "mediane", "q3", "maximum", "nb_mesures", "nb_valeurs_hors_norme"])
        for l in lignes:
            writer.writerow([l["annee"], _cellule_csv(l["scope_label"]), _cellule_csv(parametre["libelle"]),
                             cdparametre, _cellule_csv(serie[0]["cdunitereferencesiseeaux"]),
                             *(_nombre_csv(l[k]) for k in ("vmin", "q1", "median", "q3", "vmax")),
                             l["n"], l["outliersCount"]])
        return response
    libelles_ko = {"limite": "limite de qualité dépassée", "reference": "référence de qualité dépassée"}
    writer.writerow(["date", "commune", "code_insee", "reseau", "reference_prelevement", "parametre",
                     "code_parametre", "valeur", "unite", "limite_qualite", "reference_qualite", "depassement"])
    for r in serie:
        writer.writerow([
            r["dateprel"].isoformat() if r["dateprel"] else "", _cellule_csv(r["nomcommuneprinc"]),
            inseecommune, _cellule_csv(r["cdreseau"]), _cellule_csv(r["referenceprel"]),
            _cellule_csv(parametre["libelle"]), cdparametre, _nombre_csv(r["valtraduite"]),
            _cellule_csv(r["cdunitereferencesiseeaux"]), _cellule_csv(r["limitequal"]),
            _cellule_csv(r["refqual"]), libelles_ko.get(r["ko"], ""),
        ])
    return response
