from django.http import Http404, JsonResponse
from django.shortcuts import render

from apps.waterdata import purge as purge_mod
from apps.waterdata import query


def _resolve_year(request, years):
    requested = request.GET.get("annee")
    if requested and requested.isdigit() and int(requested) in years:
        return int(requested)
    return years[0] if years else None


def home(request):
    years = purge_mod.list_years_in_db()
    year = _resolve_year(request, years)
    return render(request, "frontoffice/home.html", {"years": years, "year": year})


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
    {"q": "Niort", "label": "Niort", "detail": "Recherche par nom"},
    {"q": "CHAURAY", "label": "CHAURAY", "detail": "Majuscules ou minuscules, indifférent"},
    {"q": "79191", "label": "79191", "detail": "Code Insee de Niort"},
    {"q": "2A004", "label": "2A004", "detail": "Code Insee d'Ajaccio (Corse : 2A / 2B)"},
]
AIDE_RESEAU = (
    "Saisissez au moins 3 caractères : un code réseau (UDI, 9 chiffres), le nom d'une unité "
    "de gestion ou celui de l'exploitant. Une partie du nom suffit. La recherche porte sur "
    "l'année affichée."
)
EXEMPLES_RESEAU = [
    {"q": "079000189", "label": "079000189", "detail": "Code réseau (UDI)"},
    {"q": "SERTAD", "label": "SERTAD", "detail": "Unité de gestion"},
    {"q": "SAUR", "label": "SAUR", "detail": "Exploitant (distributeur)"},
    {"q": "Grand Lyon", "label": "Grand Lyon", "detail": "Partie du nom de l'exploitant"},
]


def recherche_commune(request):
    q = request.GET.get("q", "").strip()[:100]
    resultats = []
    stats = None
    commune_label = ""
    homonymes = []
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
            resultats = query.search_plv_by_reseaux(
                cdreseaux, insee_codes=insee_codes, limit=_COMMUNE_LIST_LIMIT
            )
    historique_entry = None
    if commune_label:
        # On mémorise le code Insee (sans ambiguïté), affiché avec le nom.
        historique_entry = {"q": insee_codes[0], "label": commune_label}
    return render(request, "frontoffice/recherche_commune.html", {
        "q": q, "resultats": resultats, "stats": stats, "commune_label": commune_label,
        "homonymes": homonymes,
        "aide": AIDE_COMMUNE, "exemples": EXEMPLES_COMMUNE, "historique_entry": historique_entry,
        "liste_tronquee": stats is not None and stats["nb_prelevements"] > len(resultats),
    })


def recherche_reseau(request):
    years = purge_mod.list_years_in_db()
    year = _resolve_year(request, years)
    q = request.GET.get("q", "").strip()[:100]
    resultats = []
    trop_court = bool(q) and len(q) < query.RESEAU_SEARCH_MIN_LENGTH
    if q and not trop_court:
        resultats = query.search_plv_by_reseau_text(q, annee=year)
    return render(request, "frontoffice/recherche_reseau.html", {
        "years": years, "year": year, "q": q, "resultats": resultats,
        "trop_court": trop_court, "min_length": query.RESEAU_SEARCH_MIN_LENGTH,
        "aide": AIDE_RESEAU, "exemples": EXEMPLES_RESEAU,
        "historique_entry": {"q": q, "label": q} if resultats else None,
    })


def prelevement_detail(request, referenceprel):
    plv, results = query.get_prelevement(referenceprel)
    if not plv:
        raise Http404("Prélèvement introuvable")
    return render(request, "frontoffice/prelevement_detail.html", {
        "plv": plv, "results": results, "referenceprel": referenceprel,
        "chart_codes": list(query.CHART_PARAMETRES),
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


def graphique_parametre(request, inseecommune, cdparametre):
    label = query.CHART_PARAMETRES.get(cdparametre)
    if not label:
        raise Http404("Graphique non disponible pour ce paramètre.")
    serie = query.get_parametre_serie(inseecommune, cdparametre)
    commune_label = serie[0]["nomcommuneprinc"] if serie else inseecommune
    unite = serie[0]["cdunitereferencesiseeaux"] if serie else ""
    cddept = serie[0]["cddept"] if serie else None
    chart_data = [
        {"date": r["dateprel"].isoformat(), "value": r["valtraduite"]}
        for r in serie if r["dateprel"] is not None
    ]

    # Boîtes à moustaches (commune / département / national) par année :
    # seulement pertinentes quand la courbe couvre plusieurs années.
    annees_disponibles = sorted({r["dateprel"].year for r in serie if r["dateprel"]})
    boxplot_data = []
    boxplot_table_rows = []
    if len(annees_disponibles) > 1:
        by_year_commune = {s["annee"]: s for s in query.get_parametre_boxplot_cached(cdparametre, "commune", inseecommune)}
        by_year_dept = (
            {s["annee"]: s for s in query.get_parametre_boxplot_cached(cdparametre, "departement", cddept)}
            if cddept else {}
        )
        by_year_national = {s["annee"]: s for s in query.get_parametre_boxplot_cached(cdparametre, "national")}
        scope_labels = [("commune", "Commune"), ("departement", f"Département {cddept or ''}".strip()), ("national", "France entière")]
        for annee in annees_disponibles:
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

    return render(request, "frontoffice/graphique.html", {
        "label": label,
        "inseecommune": inseecommune,
        "commune_label": commune_label,
        "cddept": cddept,
        "serie": serie,
        "unite": unite,
        "chart_data": chart_data,
        "boxplot_data": boxplot_data,
        "boxplot_table_rows": boxplot_table_rows,
    })
