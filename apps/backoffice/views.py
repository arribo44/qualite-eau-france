import logging

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.waterdata import datagouv, ingestion, jobs
from apps.waterdata import purge as purge_mod
from apps.waterdata import query, schema

logger = logging.getLogger(__name__)

# Le back office permet d'importer et de purger des données : il est réservé
# aux comptes « staff » (et non à tout compte simplement connecté).
def login_required(view):
    return staff_member_required(view, login_url="backoffice:login")


@login_required
def dashboard(request):
    years_db = purge_mod.list_years_in_db()
    return render(request, "backoffice/dashboard.html", {
        "years_db": years_db, "tables": schema.TABLES, "kpi": query.dashboard_kpis(),
    })


@login_required
def import_view(request):
    years_disk = ingestion.list_years_on_disk()
    years_loaded = set(purge_mod.list_years_in_db())
    rows = [{"year": y, "loaded": y in years_loaded} for y in years_disk]
    return render(request, "backoffice/import.html", {"rows": rows})


@login_required
@require_POST
def import_run(request, year):
    try:
        counts = ingestion.import_year(year)
        logger.info("Import %s effectué par %s : %s", year, request.user, counts)
        detail = ", ".join(f"{schema.TABLES[t]['label']} : {c} lignes" for t, c in counts.items())
        udi = ingestion.sync_udi_com(year)
        messages.success(request, f"Import {year} terminé — {detail}. "
                                  + ingestion.describe_udi_com_sync(year, udi))
    except ingestion.IngestionError as exc:
        messages.error(request, f"Import {year} impossible : {exc}")
    return redirect("backoffice:import")


@login_required
def import_udi_com_diff(request, year):
    try:
        diffs = ingestion.diff_udi_com(year)
    except ingestion.IngestionError as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:import")
    nb_nouveaux = sum(1 for d in diffs if d["status"] == "nouveau")
    nb_modifies = sum(1 for d in diffs if d["status"] == "modifie")
    return render(request, "backoffice/import_udi_com_diff.html", {
        "year": year,
        "diffs": diffs,
        "nb_nouveaux": nb_nouveaux,
        "nb_modifies": nb_modifies,
        "annee_reference": ingestion.get_udi_com_reference_year(),
    })


@login_required
@require_POST
def import_udi_com_apply(request, year):
    inseecommune = request.POST.get("inseecommune", "")
    quartier = request.POST.get("quartier", "")
    cdreseau = request.POST.get("cdreseau", "")
    reference = ingestion.get_udi_com_reference_year()
    if reference is not None and year < reference and any(
        d["status"] == "modifie"
        and (d["incoming"]["inseecommune"], d["incoming"]["quartier"], d["incoming"]["cdreseau"])
        == (inseecommune, quartier, cdreseau)
        for d in ingestion.diff_udi_com(year)
    ):
        messages.error(request, f"Refusé : {year} est plus ancienne que l'année de référence {reference}, "
                                "elle ne peut pas remplacer des informations plus récentes.")
        return redirect("backoffice:import_udi_com_diff", year=year)
    try:
        row = ingestion.apply_udi_com_row(year, inseecommune, quartier, cdreseau)
        logger.info("UDI_COM %s : %s/%s/%s appliqué par %s",
                    year, inseecommune, quartier, cdreseau, request.user)
        messages.success(request, f"UDI_COM mis à jour : {row['nomcommune']} / {row['cdreseau']}.")
    except ingestion.IngestionError as exc:
        messages.error(request, str(exc))
    return redirect("backoffice:import_udi_com_diff", year=year)


@login_required
@require_POST
def import_udi_com_apply_all(request, year):
    try:
        result = ingestion.sync_udi_com(year)
        logger.info("UDI_COM %s synchronisée par %s : %s", year, request.user, result)
        messages.success(request, ingestion.describe_udi_com_sync(year, result))
    except ingestion.IngestionError as exc:
        messages.error(request, str(exc))
    return redirect("backoffice:import_udi_com_diff", year=year)


@login_required
def purge_view(request):
    years_db = purge_mod.list_years_in_db()
    return render(request, "backoffice/purge.html", {"years_db": years_db})


@login_required
@require_POST
def purge_run(request, year):
    counts = purge_mod.purge_year(year)
    logger.warning("Purge %s effectuée par %s : %s", year, request.user, counts)
    detail = ", ".join(f"{schema.TABLES[t]['label']} : {c} lignes supprimées" for t, c in counts.items())
    messages.success(request, f"Purge {year} terminée — {detail}.")
    return redirect("backoffice:purge")


@login_required
def table_view(request, table_key):
    if table_key not in schema.TABLES:
        raise Http404("Table inconnue")
    meta = schema.TABLES[table_key]

    filters = {col: request.GET.get(col, "").strip() for col, _, _ in meta["columns"]}
    sort = request.GET.get("sort") or None
    direction = request.GET.get("dir", "asc")
    try:
        page = int(request.GET.get("page", 1))
    except ValueError:
        page = 1

    result = query.fetch_table_page(table_key, filters, sort=sort, direction=direction, page=page)

    columns_info = [
        {
            "name": col,
            "label": result["labels"][col],
            "filter_value": filters.get(col, ""),
            "next_dir": "desc" if (sort == col and direction == "asc") else "asc",
            "active_sort": sort == col,
        }
        for col in result["columns"]
    ]

    return render(
        request,
        "backoffice/table.html",
        {
            "table_key": table_key,
            "table_label": meta["label"],
            "result": result,
            "columns_info": columns_info,
            "sort": sort,
            "direction": direction,
        },
    )


# --- Mises à jour data.gouv.fr ---------------------------------------------

_REMOTE_CACHE_KEY = "datagouv:remote"
_REMOTE_CACHE_SECONDS = 10 * 60


def _remote_years(refresh=False):
    remote = None if refresh else cache.get(_REMOTE_CACHE_KEY)
    if remote is None:
        remote = datagouv.list_remote_years()
        cache.set(_REMOTE_CACHE_KEY, remote, _REMOTE_CACHE_SECONDS)
    return remote


def _fmt_size(n):
    return f"{(n or 0) / 1024 ** 3:.1f} Go" if (n or 0) >= 1024 ** 3 else f"{(n or 0) / 1024 ** 2:.0f} Mo"


@login_required
def datagouv_view(request):
    job = jobs.read_status()
    if job and not job.get("running") and job.get("acquitte_par"):
        job = None  # résultat déjà lu et masqué
    context = {"api_error": None, "rows": [], "job": job}
    try:
        remote = _remote_years(refresh=request.GET.get("actualiser") == "1")
    except datagouv.DataGouvError as exc:
        context["api_error"] = str(exc)
        return render(request, "backoffice/datagouv.html", context)

    rows = datagouv.diagnose(remote)
    recommended = [r for r in rows if r["recommended"]]
    free = datagouv.free_space()
    need = sum(r.get("needed_space", 0) for r in recommended if r["action"] == "telecharger")
    counts = {level: sum(1 for r in rows if r["level"] == level) for level in datagouv.LEVELS}
    context.update({
        "rows": rows,
        "levels": datagouv.LEVELS,
        "counts": counts,
        "recommended": recommended,
        "recommended_plan": ",".join(f"{r['year']}:{r['action']}" for r in recommended),
        "free_space": _fmt_size(free),
        "needed_space": _fmt_size(need),
        "space_ok": free >= need,
        "leftovers": datagouv.leftover_temp_files(),
        "dataset_url": f"https://www.data.gouv.fr/fr/datasets/{datagouv.dataset_id()}/",
    })
    return render(request, "backoffice/datagouv.html", context)


@login_required
@require_POST
def datagouv_start(request):
    try:
        plan = jobs.parse_plan(request.POST.get("plan", ""))
        remote = _remote_years()
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:datagouv")
    except datagouv.DataGouvError as exc:
        messages.error(request, f"data.gouv.fr injoignable : {exc}")
        return redirect("backoffice:datagouv")

    # Contrôle serveur du plan (ne pas faire confiance au formulaire).
    by_year = {r["year"]: r for r in datagouv.diagnose(remote)}
    for year, action in plan:
        row = by_year.get(year)
        if row is None or (action == "telecharger" and year not in remote):
            messages.error(request, f"{year} n'est pas publiée sur data.gouv.fr.")
            return redirect("backoffice:datagouv")
        if action == "importer" and any(f["problem"] for f in row["files"]):
            messages.error(request, f"{year} : fichiers locaux absents ou erronés, retéléchargez l'année.")
            return redirect("backoffice:datagouv")
    need = sum(datagouv.needed_space(remote[y]) for y, a in plan if a == "telecharger")
    if datagouv.free_space() < need:
        messages.error(request, f"Espace disque insuffisant : {_fmt_size(need)} nécessaires, "
                                f"{_fmt_size(datagouv.free_space())} libres.")
        return redirect("backoffice:datagouv")

    try:
        jobs.start(plan, request.user)
    except jobs.JobBusy as exc:
        messages.warning(request, str(exc))
        return redirect("backoffice:datagouv")
    logger.info("Traitement data.gouv lancé par %s : %s", request.user, plan)
    years = ", ".join(str(y) for y, _ in plan)
    messages.info(request, f"Traitement lancé pour {years}. Vous pouvez suivre l'avancement ci-dessous "
                           "et quitter cette page sans l'interrompre.")
    return redirect("backoffice:datagouv")


@login_required
def datagouv_status(request):
    data = jobs.read_status() or {}
    data.pop("pid", None)
    return JsonResponse(data)


@login_required
@require_POST
def datagouv_acknowledge(request):
    ok = jobs.acknowledge(request.POST.get("job_id", ""), request.user)
    if request.headers.get("X-Requested-With") == "fetch":
        return JsonResponse({"ok": ok})
    return redirect("backoffice:datagouv")


@login_required
@require_POST
def datagouv_cancel(request):
    if jobs.cancel():
        logger.warning("Traitement data.gouv annulé par %s", request.user)
        messages.warning(request, "Annulation demandée : l'étape en cours est interrompue, "
                                  "les données déjà en base restent intactes.")
    else:
        messages.info(request, "Aucun traitement en cours.")
    return redirect("backoffice:datagouv")
