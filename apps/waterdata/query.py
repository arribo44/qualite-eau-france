import math
import re

from . import schema
from .duckdb_conn import get_connection

PAGE_SIZE = 50


def _rows_as_dicts(columns, rows):
    return [dict(zip(columns, row)) for row in rows]


def fetch_table_page(table_key, filters, sort=None, direction="asc", page=1, page_size=PAGE_SIZE):
    """Generic paginated/filtered/sorted browse for one of the 3 back office tables.

    `filters` is a dict of {column: text}; matching is a case-insensitive
    "contains" on every column, cast to text. Column names are only ever
    taken from the table's own whitelist (schema.TABLES), never injected
    as raw SQL from user input.
    """
    meta = schema.TABLES[table_key]
    allowed_cols = [c for c, _, _ in meta["columns"]]

    where_clauses = []
    params = []
    for col in allowed_cols:
        value = filters.get(col)
        if value:
            where_clauses.append(f'CAST("{col}" AS VARCHAR) ILIKE ?')
            params.append(f"%{value}%")
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    order_sql = ""
    if sort in allowed_cols:
        order_sql = f'ORDER BY "{sort}" {"DESC" if direction == "desc" else "ASC"}'

    page = max(page, 1)
    offset = (page - 1) * page_size
    col_list = ", ".join(f'"{c}"' for c in allowed_cols)

    with get_connection() as con:
        total = con.execute(f"SELECT COUNT(*) FROM {table_key} {where_sql}", params).fetchone()[0]
        rows = con.execute(
            f'SELECT {col_list} FROM {table_key} {where_sql} {order_sql} LIMIT ? OFFSET ?',
            params + [page_size, offset],
        ).fetchall()

    return {
        "columns": allowed_cols,
        "labels": {c: label for c, _, label in meta["columns"]},
        "rows": _rows_as_dicts(allowed_cols, rows),
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(math.ceil(total / page_size), 1),
    }


# --- Front office (public) queries -----------------------------------------

_UDI_COM_COLS = ["inseecommune", "nomcommune", "quartier", "cdreseau", "nomreseau", "debutalim"]
_PLV_LIST_COLS = [
    "referenceprel", "cdreseau", "nomcommuneprinc", "dateprel", "heureprel",
    "conclusionprel", "ugelib", "distrlib",
    "plvconformitebacterio", "plvconformitechimique",
    "plvconformitereferencebact", "plvconformitereferencechim",
]
_PLV_DETAIL_COLS = [
    "cddept", "cdreseau", "inseecommuneprinc", "nomcommuneprinc", "cdreseauamont",
    "nomreseauamont", "pourcentdebit", "referenceprel", "dateprel", "heureprel",
    "conclusionprel", "ugelib", "distrlib", "moalib", "plvconformitebacterio",
    "plvconformitechimique", "plvconformitereferencebact", "plvconformitereferencechim", "annee",
]
_RESULT_DETAIL_COLS = [
    "libwebparametre", "libminparametre", "rqana", "valtraduite",
    "cdunitereferencesiseeaux", "limitequal", "refqual", "qualitparam", "insituana",
    "cdparametre",
]

# Paramètres pour lesquels le front office propose un graphique d'évolution
# chronologique (clé = RESULT.cdparametre, valeur = libellé affiché).
# Graphique d'évolution : proposé pour tout paramètre quantitatif mesuré au
# moins GRAPHIQUE_MIN_MESURES fois dans la commune.
GRAPHIQUE_MIN_MESURES = 2


def autocomplete_communes(prefix, limit=10):
    """Distinct commune name suggestions for the front office search-as-you-type,
    matched on nomcommune or inseecommune starting with `prefix`."""
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT DISTINCT nomcommune, inseecommune
            FROM udi_com
            WHERE nomcommune ILIKE ? OR inseecommune ILIKE ?
            ORDER BY nomcommune
            LIMIT ?
            """,
            [f"{prefix}%", f"{prefix}%", limit],
        ).fetchall()
    return [{"nomcommune": r[0], "inseecommune": r[1]} for r in rows]


def _is_insee_code(text):
    """Code Insee commune : 5 caractères, chiffres (ou 2A/2B pour la Corse)."""
    t = text.upper()
    return len(t) == 5 and (t.isdigit() or (t[:2] in ("2A", "2B") and t[2:].isdigit()))


def search_udi_com(commune, limit=200):
    """Match on the Insee code when `commune` looks like one, otherwise an
    exact case-insensitive match on the name - so a search for "TOULOUSE"
    doesn't also return neighbouring communes whose name merely contains
    that string.

    Un nom peut correspondre à plusieurs communes homonymes (≈1 500 noms en
    France) : l'appelant doit regrouper par `inseecommune` et faire choisir
    l'utilisateur plutôt que de mélanger leurs données.

    UDI_COM has no `annee` column (it's not year-scoped, see schema.py).
    """
    if _is_insee_code(commune):
        where, params = "inseecommune = ?", [commune.upper()]
    else:
        where, params = "LOWER(nomcommune) = LOWER(?)", [commune]
    col_list = ", ".join(_UDI_COM_COLS)
    with get_connection() as con:
        rows = con.execute(
            f"SELECT {col_list} FROM udi_com WHERE {where} "
            f"ORDER BY nomcommune, inseecommune LIMIT ?",
            params + [limit],
        ).fetchall()
    return _rows_as_dicts(_UDI_COM_COLS, rows)


# Filtres de conformité proposés sur la recherche par commune
# (clé -> (libellé, condition SQL sur les codes officiels)).
CONFORMITE_FILTRES = {
    "conforme": ("Conformes (limites)",
                 "plvconformitebacterio IN ('C', 'S') AND plvconformitechimique IN ('C', 'S')"),
    "non_conforme": ("Non conformes (limites)",
                     "(plvconformitebacterio = 'N' OR plvconformitechimique = 'N')"),
    "derogation": ("Sous dérogation",
                   "(plvconformitebacterio = 'D' OR plvconformitechimique = 'D')"),
    "reference": ("Références dépassées",
                  "(plvconformitereferencebact = 'N' OR plvconformitereferencechim = 'N')"),
}


def _apply_filtres(where, params, filtres):
    """Ajoute à `where`/`params` les filtres (valeurs déjà validées) :
    {"annee": int, "cddept": str, "reseau": str, "conformite": clé}."""
    filtres = filtres or {}
    if filtres.get("annee"):
        where.append("EXTRACT(YEAR FROM dateprel) = ?")
        params.append(filtres["annee"])
    if filtres.get("cddept"):
        where.append("cddept = ?")
        params.append(filtres["cddept"])
    if filtres.get("reseau"):
        where.append("cdreseau = ?")
        params.append(filtres["reseau"])
    if filtres.get("conformite") in CONFORMITE_FILTRES:
        where.append(CONFORMITE_FILTRES[filtres["conformite"]][1])


def _plv_commune_where(cdreseaux, insee_codes, annee=None, filtres=None):
    """`insee_codes` restricts to prélèvements whose principal commune
    (inseecommuneprinc) is one of these communes - a réseau/UDI can serve
    several communes, but the commune search should only surface that
    commune's own prélèvements, not its neighbours on the same network.
    On filtre sur le code Insee et non sur le nom, pour ne pas mélanger des
    communes homonymes.

    `filtres` (optionnel, valeurs déjà validées) : {"annee": int,
    "reseau": str, "conformite": clé de CONFORMITE_FILTRES}."""
    placeholders = ", ".join("?" for _ in cdreseaux)
    where = [f"cdreseau IN ({placeholders})"]
    params = list(cdreseaux)
    if insee_codes:
        placeholders_c = ", ".join("?" for _ in insee_codes)
        where.append(f"inseecommuneprinc IN ({placeholders_c})")
        params += list(insee_codes)
    if annee:
        where.append("annee = ?")
        params.append(annee)
    _apply_filtres(where, params, filtres)
    return " AND ".join(where), params


def search_plv_by_reseaux(cdreseaux, annee=None, insee_codes=None, limit=500,
                          filtres=None, ordre="desc"):
    if not cdreseaux:
        return []
    where_sql, params = _plv_commune_where(cdreseaux, insee_codes, annee, filtres)
    col_list = ", ".join(_PLV_LIST_COLS)
    direction = "ASC" if ordre == "asc" else "DESC"
    with get_connection() as con:
        rows = con.execute(
            f"SELECT {col_list} FROM plv WHERE {where_sql} "
            f"ORDER BY dateprel {direction}, heureprel {direction} LIMIT ?",
            params + [limit],
        ).fetchall()
    return _rows_as_dicts(_PLV_LIST_COLS, rows)


def count_plv_by_reseaux(cdreseaux, insee_codes=None, filtres=None):
    if not cdreseaux:
        return 0
    where_sql, params = _plv_commune_where(cdreseaux, insee_codes, None, filtres)
    with get_connection() as con:
        return con.execute(f"SELECT COUNT(*) FROM plv WHERE {where_sql}", params).fetchone()[0]


def facets_plv_by_reseaux(cdreseaux, insee_codes=None):
    """Valeurs proposées dans les filtres : années et réseaux réellement
    présents pour la commune, avec leur nombre de prélèvements."""
    if not cdreseaux:
        return {"annees": [], "reseaux": []}
    where_sql, params = _plv_commune_where(cdreseaux, insee_codes)
    with get_connection() as con:
        annees = con.execute(
            f"SELECT CAST(EXTRACT(YEAR FROM dateprel) AS INTEGER) AS a, COUNT(*) FROM plv "
            f"WHERE {where_sql} AND dateprel IS NOT NULL GROUP BY a ORDER BY a DESC",
            params,
        ).fetchall()
        reseaux = con.execute(
            f"SELECT cdreseau, ANY_VALUE(ugelib), COUNT(*) FROM plv WHERE {where_sql} "
            f"GROUP BY cdreseau ORDER BY COUNT(*) DESC, cdreseau",
            params,
        ).fetchall()
    return {
        "annees": [{"annee": a, "n": n} for a, n in annees],
        "reseaux": [{"cdreseau": c, "ugelib": u or "", "n": n} for c, u, n in reseaux],
    }


def stats_plv_by_reseaux(cdreseaux, insee_codes=None):
    """Compteurs calculés en SQL sur l'ensemble des prélèvements (et non sur
    la liste affichée, qui est tronquée).

    La conformité s'appuie sur les codes officiels des colonnes
    plvconformitebacterio / plvconformitechimique (limites de qualité,
    seuils sanitaires réglementaires) : C = conforme, N = non conforme,
    S = sans objet, D = dérogation. Le texte libre `conclusionprel` n'est
    pas fiable (« non conforme », « non-conforme », « ne satisfaisant
    pas »…). Les références de qualité (indicateurs de fonctionnement, sans
    enjeu sanitaire direct) sont comptées à part.
    """
    empty = {"nb_annees": 0, "nb_prelevements": 0, "nb_ok": 0,
             "nb_non_conformes": 0, "nb_derogations": 0, "nb_ref_non_conformes": 0}
    if not cdreseaux:
        return empty
    where_sql, params = _plv_commune_where(cdreseaux, insee_codes)
    with get_connection() as con:
        row = con.execute(
            f"""
            SELECT
                COUNT(DISTINCT EXTRACT(YEAR FROM dateprel)),
                COUNT(*),
                COUNT(*) FILTER (WHERE plvconformitebacterio IN ('C', 'S')
                                   AND plvconformitechimique IN ('C', 'S')),
                COUNT(*) FILTER (WHERE plvconformitebacterio = 'N'
                                    OR plvconformitechimique = 'N'),
                COUNT(*) FILTER (WHERE (plvconformitebacterio = 'D' OR plvconformitechimique = 'D')
                                   AND plvconformitebacterio <> 'N'
                                   AND plvconformitechimique <> 'N'),
                COUNT(*) FILTER (WHERE plvconformitereferencebact = 'N'
                                    OR plvconformitereferencechim = 'N')
            FROM plv WHERE {where_sql}
            """,
            params,
        ).fetchone()
    return dict(zip(empty.keys(), row))


RESEAU_SEARCH_MIN_LENGTH = 3

# Au-delà, la liste des réseaux proposés dans le filtre est tronquée
# (choisir d'abord un département pour la réduire).
RESEAU_FACET_LIMIT = 300


def _plv_text_where(text, filtres=None):
    where = ["(cdreseau ILIKE ? OR ugelib ILIKE ? OR distrlib ILIKE ?)"]
    params = [f"%{text}%"] * 3
    _apply_filtres(where, params, filtres)
    return " AND ".join(where), params


def search_plv_by_reseau_text(text, annee=None, limit=500, filtres=None, ordre="desc"):
    if len(text) < RESEAU_SEARCH_MIN_LENGTH:
        return []
    filtres = dict(filtres or {})
    if annee and not filtres.get("annee"):
        filtres["annee"] = annee
    where_sql, params = _plv_text_where(text, filtres)
    col_list = ", ".join(_PLV_LIST_COLS)
    direction = "ASC" if ordre == "asc" else "DESC"
    with get_connection() as con:
        rows = con.execute(
            f"SELECT {col_list} FROM plv WHERE {where_sql} "
            f"ORDER BY dateprel {direction}, heureprel {direction} LIMIT ?",
            params + [limit],
        ).fetchall()
    return _rows_as_dicts(_PLV_LIST_COLS, rows)


def count_plv_by_reseau_text(text, filtres=None):
    where_sql, params = _plv_text_where(text, filtres)
    with get_connection() as con:
        return con.execute(f"SELECT COUNT(*) FROM plv WHERE {where_sql}", params).fetchone()[0]


def stats_plv_by_reseau_text(text):
    """Mêmes indicateurs que pour une commune, plus le périmètre couvert
    (réseaux, communes, départements, distributeurs)."""
    where_sql, params = _plv_text_where(text)
    with get_connection() as con:
        row = con.execute(f"""
            SELECT COUNT(DISTINCT EXTRACT(YEAR FROM dateprel)), COUNT(*),
                   COUNT(*) FILTER (WHERE {CONFORMITE_FILTRES["conforme"][1]}),
                   COUNT(*) FILTER (WHERE {CONFORMITE_FILTRES["non_conforme"][1]}),
                   COUNT(*) FILTER (WHERE {CONFORMITE_FILTRES["derogation"][1]}
                                      AND plvconformitebacterio <> 'N' AND plvconformitechimique <> 'N'),
                   COUNT(*) FILTER (WHERE {CONFORMITE_FILTRES["reference"][1]}),
                   COUNT(DISTINCT cdreseau), COUNT(DISTINCT inseecommuneprinc),
                   COUNT(DISTINCT cddept), COUNT(DISTINCT distrlib)
            FROM plv WHERE {where_sql}
        """, params).fetchone()
    keys = ["nb_annees", "nb_prelevements", "nb_ok", "nb_non_conformes", "nb_derogations",
            "nb_ref_non_conformes", "nb_reseaux", "nb_communes", "nb_departements", "nb_distributeurs"]
    return dict(zip(keys, row))


def facets_plv_by_reseau_text(text, cddept=None):
    """Années, départements et réseaux disponibles pour la recherche. Les
    réseaux sont restreints au département choisi (filtres en cascade)."""
    where_sql, params = _plv_text_where(text)
    where_r, params_r = _plv_text_where(text, {"cddept": cddept})
    with get_connection() as con:
        annees = con.execute(
            f"SELECT CAST(EXTRACT(YEAR FROM dateprel) AS INTEGER) AS a, COUNT(*) FROM plv "
            f"WHERE {where_sql} AND dateprel IS NOT NULL GROUP BY a ORDER BY a DESC", params,
        ).fetchall()
        depts = con.execute(
            f"SELECT cddept, COUNT(*) FROM plv WHERE {where_sql} AND cddept IS NOT NULL "
            f"GROUP BY cddept ORDER BY cddept", params,
        ).fetchall()
        reseaux = con.execute(
            f"SELECT cdreseau, ANY_VALUE(ugelib), COUNT(*) FROM plv WHERE {where_r} "
            f"GROUP BY cdreseau ORDER BY COUNT(*) DESC, cdreseau", params_r,
        ).fetchall()
    return {
        "annees": [{"annee": a, "n": n} for a, n in annees],
        "departements": [{"cddept": d, "n": n} for d, n in depts],
        "reseaux": [{"cdreseau": c, "ugelib": u or "", "n": n} for c, u, n in reseaux],
    }


def get_prelevement(referenceprel, cdreseau=None):
    """Un prélèvement peut être rattaché à plusieurs réseaux (réseau
    principal et réseaux amont : ~220 000 cas, jusqu'à 66 réseaux). On
    affiche la ligne du réseau demandé (celui de la ligne cliquée dans la
    liste), et on renvoie aussi la liste de tous les réseaux concernés."""
    plv_col_list = ", ".join(_PLV_DETAIL_COLS)
    result_col_list = ", ".join(_RESULT_DETAIL_COLS)
    with get_connection() as con:
        plv_row = con.execute(
            f"SELECT {plv_col_list} FROM plv WHERE referenceprel = ? "
            f"ORDER BY (cdreseau = ?) DESC NULLS LAST, cdreseau LIMIT 1",
            [referenceprel, cdreseau or ""],
        ).fetchone()
        reseaux = con.execute(
            "SELECT cdreseau, ANY_VALUE(ugelib), ANY_VALUE(cdreseauamont), ANY_VALUE(pourcentdebit) "
            "FROM plv WHERE referenceprel = ? GROUP BY cdreseau ORDER BY cdreseau",
            [referenceprel],
        ).fetchall()
        result_rows = con.execute(
            f"SELECT {result_col_list} FROM result WHERE referenceprel = ? "
            f"ORDER BY libwebparametre",
            [referenceprel],
        ).fetchall()

    plv = dict(zip(_PLV_DETAIL_COLS, plv_row)) if plv_row else None
    if plv is not None:
        plv["reseaux"] = [
            {"cdreseau": c, "ugelib": u or "", "cdreseauamont": a, "pourcentdebit": d}
            for c, u, a, d in reseaux
        ]
    results = _rows_as_dicts(_RESULT_DETAIL_COLS, result_rows)
    return plv, results


_SERIE_COLS = ["dateprel", "valtraduite", "cdunitereferencesiseeaux", "nomcommuneprinc", "cddept",
               "referenceprel", "cdreseau", "limitequal", "refqual", "qualitparam"]

# Prélèvements d'une commune, une ligne par prélèvement : dans PLV, un
# prélèvement apparaît une fois par réseau concerné (réseau + réseaux
# alimentés) et serait sinon compté plusieurs fois.
_PLV_COMMUNE_UNIQUE = """
    SELECT referenceprel, MIN(cdreseau) AS cdreseau, any_value(dateprel) AS dateprel,
           any_value(nomcommuneprinc) AS nomcommuneprinc, any_value(cddept) AS cddept
    FROM plv WHERE inseecommuneprinc = ? AND dateprel IS NOT NULL
    GROUP BY referenceprel
"""
_QUANTITATIF = "r.valtraduite IS NOT NULL AND COALESCE(r.qualitparam, '') <> 'O'"


def get_parametre_serie(inseecommune, cdparametre):
    """Mesures chronologiques d'un paramètre quantitatif pour les prélèvements
    dont la commune principale est `inseecommune` (graphique d'évolution)."""
    with get_connection() as con:
        rows = con.execute(
            f"""
            SELECT p.dateprel, r.valtraduite, r.cdunitereferencesiseeaux, p.nomcommuneprinc, p.cddept,
                   r.referenceprel, p.cdreseau, r.limitequal, r.refqual, r.qualitparam
            FROM result r JOIN ({_PLV_COMMUNE_UNIQUE}) p ON p.referenceprel = r.referenceprel
            WHERE r.cdparametre = ? AND {_QUANTITATIF}
            ORDER BY p.dateprel, r.referenceprel
            """,
            [inseecommune, cdparametre],
        ).fetchall()
    return _rows_as_dicts(_SERIE_COLS, rows)


def parametres_graphables(inseecommune):
    """Codes des paramètres quantitatifs mesurés au moins
    GRAPHIQUE_MIN_MESURES fois dans la commune (icône graphique du détail)."""
    with get_connection() as con:
        rows = con.execute(
            f"""
            SELECT r.cdparametre
            FROM result r
            WHERE r.referenceprel IN (SELECT referenceprel FROM plv WHERE inseecommuneprinc = ?)
              AND {_QUANTITATIF}
            GROUP BY r.cdparametre HAVING COUNT(*) >= ?
            """,
            [inseecommune, GRAPHIQUE_MIN_MESURES],
        ).fetchall()
    return {r[0] for r in rows}


def bornes_seuil(seuil):
    """« >=6,5 et <=9 unité pH » -> {"min": 6.5, "max": 9.0} ; « <=50 mg/L »
    -> {"min": None, "max": 50.0} (pour tracer les seuils sur un graphique)."""
    bornes = {"min": None, "max": None}
    for op, n in _SEUIL_RE.findall(seuil or ""):
        bornes["max" if op in ("<=", "<") else "min"] = float(n.replace(",", "."))
    return bornes


_BOXPLOT_COLS = ["annee", "vmin", "q1", "median", "q3", "vmax", "n"]


def _boxplot_where(cdparametre, scope, value):
    """Filtre sur RESULT seul (une ligne par analyse, pas de doublon) ; la
    colonne annee de RESULT est l'année du prélèvement."""
    where = ["r.cdparametre = ?", _QUANTITATIF]
    params = [cdparametre]
    if scope == "commune":
        where.append("r.referenceprel IN (SELECT referenceprel FROM plv WHERE inseecommuneprinc = ?)")
        params.append(value)
    elif scope == "departement":
        where.append("r.cddept = ?")
        params.append(value)
    return " AND ".join(where), params


def get_parametre_boxplot(cdparametre, scope, value=None):
    """Per-year box-plot stats for one parameter, scoped to a commune
    (`scope="commune"`, `value`=inseecommune), a département
    (`scope="departement"`, `value`=cddept), or nationally
    (`scope="national"`) - used to compare a commune's distribution against
    its département and the whole country.

    Whiskers follow the standard Tukey convention (extend to the most
    extreme point within 1.5x the IQR, clipped to the actual min/max);
    points beyond that are returned separately as `outliers` so a lone
    data-entry error (e.g. a pH of 8902) doesn't blow up the chart's scale.
    """
    where_sql, params = _boxplot_where(cdparametre, scope, value)
    with get_connection() as con:
        stats_rows = con.execute(
            f"""
            SELECT r.annee AS annee_prel,
                   MIN(r.valtraduite), QUANTILE_CONT(r.valtraduite, 0.25),
                   MEDIAN(r.valtraduite), QUANTILE_CONT(r.valtraduite, 0.75),
                   MAX(r.valtraduite), COUNT(*)
            FROM result r
            WHERE {where_sql}
            GROUP BY annee_prel
            ORDER BY annee_prel
            """,
            params,
        ).fetchall()
        stats = _rows_as_dicts(_BOXPLOT_COLS, stats_rows)

        for s in stats:
            iqr = s["q3"] - s["q1"]
            s["whisker_low"] = max(s["vmin"], s["q1"] - 1.5 * iqr)
            s["whisker_high"] = min(s["vmax"], s["q3"] + 1.5 * iqr)
            s["outliers"] = []

        if stats:
            outlier_rows = con.execute(
                f"""
                WITH filtered AS (
                    SELECT r.valtraduite AS v, r.annee AS annee_prel
                    FROM result r
                    WHERE {where_sql}
                ),
                withq AS (
                    SELECT v, annee_prel,
                           QUANTILE_CONT(v, 0.25) OVER (PARTITION BY annee_prel) AS q1,
                           QUANTILE_CONT(v, 0.75) OVER (PARTITION BY annee_prel) AS q3
                    FROM filtered
                )
                SELECT annee_prel, v FROM withq
                WHERE v < q1 - 1.5 * (q3 - q1) OR v > q3 + 1.5 * (q3 - q1)
                ORDER BY annee_prel, v
                """,
                params,
            ).fetchall()
            by_year = {s["annee"]: s for s in stats}
            for annee_prel, v in outlier_rows:
                by_year[annee_prel]["outliers"].append(v)

    return stats


# --- Cache des statistiques lourdes ----------------------------------------
# Les boîtes à moustaches départementales et nationales parcourent des
# dizaines de millions de lignes : elles sont mises en cache, et le cache est
# invalidé (changement de version) à chaque import ou purge.

_DATA_VERSION_KEY = "waterdata:data_version"
_BOXPLOT_CACHE_SECONDS = 6 * 3600


def _data_version():
    from django.core.cache import cache
    version = cache.get(_DATA_VERSION_KEY)
    if version is None:
        version = 1
        cache.add(_DATA_VERSION_KEY, version, None)
    return version


def invalidate_cache():
    """À appeler après toute modification des données (import, purge)."""
    from django.core.cache import cache
    try:
        cache.incr(_DATA_VERSION_KEY)
    except ValueError:
        cache.set(_DATA_VERSION_KEY, 2, None)


def get_parametre_boxplot_cached(cdparametre, scope, value=None):
    from django.core.cache import cache
    key = f"waterdata:boxplot2:v{_data_version()}:{cdparametre}:{scope}:{value or ''}"
    stats = cache.get(key)
    if stats is None:
        stats = get_parametre_boxplot(cdparametre, scope, value)
        cache.set(key, stats, _BOXPLOT_CACHE_SECONDS)
    return stats


# --- Indicateurs du tableau de bord (back office) ---------------------------

_LIMITES_OK = "plvconformitebacterio IN ('C', 'S') AND plvconformitechimique IN ('C', 'S')"
_LIMITES_NC = "(plvconformitebacterio = 'N' OR plvconformitechimique = 'N')"
_DEROGATION = "(plvconformitebacterio = 'D' OR plvconformitechimique = 'D')"
_REF_NC = "(plvconformitereferencebact = 'N' OR plvconformitereferencechim = 'N')"


def _pct(part, total):
    return round(100 * part / total, 1) if total else None


def dashboard_kpis():
    """Chiffres clés de la base, mis en cache jusqu'au prochain import/purge."""
    from django.core.cache import cache
    key = f"waterdata:dashboard:v{_data_version()}"
    data = cache.get(key)
    if data is not None:
        return data

    with get_connection() as con:
        g = con.execute(f"""
            SELECT COUNT(*), COUNT(DISTINCT inseecommuneprinc), COUNT(DISTINCT cdreseau),
                   COUNT(DISTINCT cddept), COUNT(DISTINCT distrlib),
                   COUNT(*) FILTER (WHERE {_LIMITES_OK}), COUNT(*) FILTER (WHERE {_LIMITES_NC}),
                   COUNT(*) FILTER (WHERE {_DEROGATION}), COUNT(*) FILTER (WHERE {_REF_NC}),
                   MIN(dateprel), MAX(dateprel)
            FROM plv
        """).fetchone()
        nb_resultats, nb_parametres = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT cdparametre) FROM result").fetchone()
        udi_communes, udi_reseaux = con.execute(
            "SELECT COUNT(DISTINCT inseecommune), COUNT(DISTINCT cdreseau) FROM udi_com").fetchone()
        results_by_year = dict(con.execute(
            "SELECT annee, COUNT(*) FROM result WHERE annee IS NOT NULL GROUP BY annee").fetchall())
        years = con.execute(f"""
            SELECT annee, COUNT(*), COUNT(DISTINCT inseecommuneprinc), COUNT(DISTINCT cdreseau),
                   COUNT(*) FILTER (WHERE {_LIMITES_OK}), COUNT(*) FILTER (WHERE {_LIMITES_NC}),
                   COUNT(*) FILTER (WHERE {_REF_NC})
            FROM plv WHERE annee IS NOT NULL GROUP BY annee ORDER BY annee DESC
        """).fetchall()
        depts = con.execute(f"""
            SELECT cddept, COUNT(*) AS n, COUNT(*) FILTER (WHERE {_LIMITES_NC}) AS nc
            FROM plv WHERE cddept IS NOT NULL GROUP BY cddept HAVING COUNT(*) >= 100
            ORDER BY nc * 1.0 / n DESC, nc DESC LIMIT 5
        """).fetchall()

    (nb_plv, nb_communes, nb_reseaux, nb_depts, nb_distrib,
     nb_ok, nb_nc, nb_derog, nb_ref_nc, date_min, date_max) = g
    data = {
        "nb_prelevements": nb_plv,
        "nb_resultats": nb_resultats,
        "nb_communes": nb_communes,
        "nb_reseaux": nb_reseaux,
        "nb_departements": nb_depts,
        "nb_distributeurs": nb_distrib,
        "nb_parametres": nb_parametres,
        "udi_communes": udi_communes,
        "udi_reseaux": udi_reseaux,
        "nb_conformes": nb_ok,
        "nb_non_conformes": nb_nc,
        "nb_derogations": nb_derog,
        "nb_ref_non_conformes": nb_ref_nc,
        "taux_conformite": _pct(nb_ok, nb_plv),
        "taux_non_conformite": _pct(nb_nc, nb_plv),
        "date_min": date_min,
        "date_max": date_max,
        "par_annee": [
            {"annee": a, "prelevements": n, "resultats": results_by_year.get(a, 0),
             "communes": c, "reseaux": r, "taux_conformite": _pct(ok, n),
             "non_conformes": nc, "taux_non_conformite": _pct(nc, n), "ref_non_conformes": ref}
            for a, n, c, r, ok, nc, ref in years
        ],
        "departements_nc": [
            {"cddept": d, "prelevements": n, "non_conformes": nc, "taux": _pct(nc, n)}
            for d, n, nc in depts
        ],
    }
    cache.set(key, data, _BOXPLOT_CACHE_SECONDS)
    return data


# --- Dépassements des limites / références de qualité -----------------------

# Formats rencontrés : "<=50 mg/L", ">=6,5 et <=9 unité pH", "<=0 n/(100mL)".
_SEUIL_RE = re.compile(r"(<=|>=|<|>)\s*(\d+(?:[.,]\d+)?)")
_OPERATEURS = {
    "<=": lambda v, n: v <= n, ">=": lambda v, n: v >= n,
    "<": lambda v, n: v < n, ">": lambda v, n: v > n,
}


def _depasse(valeur, seuil):
    """True si la valeur ne respecte pas le seuil, False si elle le respecte,
    None si on ne peut pas conclure (pas de valeur ou seuil non interprétable)."""
    if valeur is None or not seuil:
        return None
    conditions = _SEUIL_RE.findall(seuil)
    if not conditions:
        return None
    try:
        v = float(valeur)
    except (TypeError, ValueError):
        return None
    return any(not _OPERATEURS[op](v, float(n.replace(",", "."))) for op, n in conditions)


def evaluer_depassements(results):
    """Ajoute à chaque résultat la clé "ko" : "limite" (limite de qualité
    dépassée), "reference" (référence de qualité dépassée) ou None.
    Les paramètres qualitatifs (qualitparam = "O") ne sont pas évalués."""
    for r in results:
        r["ko"] = None
        if r.get("qualitparam") == "O":
            continue
        if _depasse(r.get("valtraduite"), r.get("limitequal")):
            r["ko"] = "limite"
        elif _depasse(r.get("valtraduite"), r.get("refqual")):
            r["ko"] = "reference"
    return results


# --- Recherche par paramètre ------------------------------------------------

_PARAM_CACHE_SECONDS = 6 * 3600
PARAMETRE_LIST_LIMIT = 500
PARAMETRE_CANDIDATS_LIMIT = 30

# Filtre « dépassement » de la recherche par paramètre : clé -> libellé.
DEPASSEMENT_FILTRES = {
    "limite": "Limite de qualité dépassée",
    "reference": "Référence de qualité dépassée",
    "depassement": "Tout dépassement (limite ou référence)",
}
PARAMETRE_ORDRES = {
    "desc": "Plus récents d'abord",
    "asc": "Plus anciens d'abord",
    "valeur": "Valeurs les plus élevées",
}


def _cached(key, compute, timeout=_PARAM_CACHE_SECONDS):
    from django.core.cache import cache
    key = f"waterdata:v{_data_version()}:{key}"
    value = cache.get(key)
    if value is None:
        value = compute()
        cache.set(key, value, timeout)
    return value


def _sans_accents(texte):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", texte or "")
                   if unicodedata.category(c) != "Mn").lower()


def catalogue_parametres():
    """Tous les paramètres analysés : code, libellé, sigle, unité, nombre
    d'analyses, paramètre qualitatif ou non. Mis en cache."""
    def compute():
        with get_connection() as con:
            rows = con.execute(
                """
                SELECT cdparametre, mode(libminparametre), mode(cdparametresiseeaux),
                       mode(cdunitereferencesiseeaux), COUNT(*),
                       AVG(CASE WHEN qualitparam = 'O' THEN 1 ELSE 0 END) > 0.5
                FROM result WHERE cdparametre IS NOT NULL
                GROUP BY cdparametre
                """
            ).fetchall()
        catalogue = [
            {"cdparametre": cd, "libelle": lib or cd, "sigle": sigle or "", "unite": unite or "",
             "n": n, "qualitatif": bool(qual)}
            for cd, lib, sigle, unite, n, qual in rows
        ]
        catalogue.sort(key=lambda p: -p["n"])
        return catalogue
    return _cached("catalogue_parametres", compute)


def _parametre_par_code(cdparametre):
    return next((p for p in catalogue_parametres() if p["cdparametre"] == cdparametre), None)


def chercher_parametres(texte, limit=PARAMETRE_CANDIDATS_LIMIT):
    """Paramètres dont le code, le sigle ou le libellé correspond au texte
    (sans tenir compte des accents ni de la casse). Les correspondances
    exactes passent en premier, puis début de libellé, puis le reste ;
    à rang égal, les paramètres les plus analysés d'abord."""
    t = _sans_accents(texte.strip())
    if not t:
        return []
    trouves = []
    for p in catalogue_parametres():
        lib = _sans_accents(p["libelle"])
        sigle = p["sigle"].lower()
        if t in (p["cdparametre"].lower(), sigle) or t == lib:
            rang = 0
        elif lib.startswith(t) or sigle.startswith(t):
            rang = 1
        elif t in lib:
            rang = 2
        else:
            continue
        trouves.append((rang, -p["n"], p))
    trouves.sort(key=lambda x: (x[0], x[1]))
    return [p for _, _, p in trouves[:limit]]


def resoudre_parametre(texte):
    """(paramètre, candidats) : un paramètre s'il est identifié sans
    ambiguïté (code, sigle ou libellé exact, ou une seule correspondance),
    sinon la liste des candidats à proposer."""
    candidats = chercher_parametres(texte)
    exacts = [p for p in candidats if _sans_accents(texte.strip()) in (
        p["cdparametre"].lower(), p["sigle"].lower(), _sans_accents(p["libelle"]))]
    if len(exacts) == 1:
        return exacts[0], []
    if len(candidats) == 1:
        return candidats[0], []
    return None, candidats


def _seuils_sql(colonne, seuils):
    """Condition SQL « la valeur dépasse le seuil » pour la colonne de seuil
    donnée (limitequal ou refqual), à partir des seuils textuels connus pour
    le paramètre. Mêmes règles que evaluer_depassements(). Les opérateurs
    viennent d'une liste fixe et les nombres sont passés en paramètres."""
    assert colonne in ("limitequal", "refqual")
    parts, params = [], []
    for seuil in seuils:
        conditions = _SEUIL_RE.findall(seuil or "")
        if not conditions:
            continue
        violation = " OR ".join(f"NOT (r.valtraduite {op} ?)" for op, _ in conditions
                                if op in _OPERATEURS)
        parts.append(f"(r.{colonne} = ? AND ({violation}))")
        params.append(seuil)
        params.extend(float(n.replace(",", ".")) for _, n in conditions)
    if not parts:
        return "FALSE", []
    return ("(COALESCE(r.qualitparam, '') <> 'O' AND r.valtraduite IS NOT NULL AND ("
            + " OR ".join(parts) + "))"), params


def info_parametre(cdparametre):
    """Fiche d'un paramètre : entrée du catalogue + seuils connus + années et
    départements disponibles (pour les filtres). None si inconnu."""
    base = _parametre_par_code(cdparametre)
    if base is None:
        return None

    def compute():
        with get_connection() as con:
            seuils = con.execute(
                "SELECT DISTINCT limitequal, refqual FROM result WHERE cdparametre = ?",
                [cdparametre]).fetchall()
            annees = con.execute(
                "SELECT annee, COUNT(*) FROM result WHERE cdparametre = ? "
                "GROUP BY annee ORDER BY annee DESC", [cdparametre]).fetchall()
            depts = con.execute(
                "SELECT cddept, COUNT(*) FROM result WHERE cdparametre = ? AND cddept IS NOT NULL "
                "GROUP BY cddept ORDER BY cddept", [cdparametre]).fetchall()
        limites = sorted({lq for lq, _ in seuils if lq})
        references = sorted({rq for _, rq in seuils if rq})
        return {
            **base,
            "limites": limites, "references": references,
            "a_limite": bool(_SEUIL_RE.search(" ".join(limites))),
            "a_reference": bool(_SEUIL_RE.search(" ".join(references))),
            "annees": [{"annee": a, "n": n} for a, n in annees],
            "departements": [{"cddept": d, "n": n} for d, n in depts],
        }
    return _cached(f"info_parametre:{cdparametre}", compute)


def _parametre_where(info, filtres, avec_depassement=True):
    """Clause WHERE sur result (alias r) + paramètres, et expressions de
    dépassement (limite, référence)."""
    ko_lim, p_lim = _seuils_sql("limitequal", info["limites"])
    ko_ref, p_ref = _seuils_sql("refqual", info["references"])
    where, params = ["r.cdparametre = ?"], [info["cdparametre"]]
    if filtres.get("annee"):
        where.append("r.annee = ?")
        params.append(filtres["annee"])
    if filtres.get("cddept"):
        where.append("r.cddept = ?")
        params.append(filtres["cddept"])
    depassement = filtres.get("depassement") if avec_depassement else None
    if depassement == "limite":
        where.append(ko_lim)
        params += p_lim
    elif depassement == "reference":
        where.append(ko_ref)
        params += p_ref
    elif depassement == "depassement":
        where.append(f"({ko_lim} OR {ko_ref})")
        params += p_lim + p_ref
    return " AND ".join(where), params, (ko_lim, p_lim), (ko_ref, p_ref)


_PARAM_LIST_COLS = [
    "referenceprel", "valtraduite", "rqana", "qualitparam", "unite", "limitequal", "refqual",
    "ko", "dateprel", "inseecommuneprinc", "nomcommuneprinc", "cddept", "cdreseau", "ugelib",
]


def analyses_parametre(info, filtres, ordre="desc", limit=PARAMETRE_LIST_LIMIT):
    """Analyses d'un paramètre avec le prélèvement correspondant (date,
    commune, réseau), triées puis limitées. Un prélèvement rattaché à
    plusieurs réseaux n'apparaît qu'une fois (premier réseau par code)."""
    where, params, (ko_lim, p_lim), (ko_ref, p_ref) = _parametre_where(info, filtres)
    order = {
        "asc": "p.dateprel ASC, r.referenceprel",
        "valeur": "r.valtraduite DESC NULLS LAST, p.dateprel DESC, r.referenceprel",
    }.get(ordre, "p.dateprel DESC, r.referenceprel")
    sql = f"""
        WITH r AS (
            SELECT r.referenceprel, r.valtraduite, r.rqana, r.qualitparam,
                   r.cdunitereferencesiseeaux AS unite, r.limitequal, r.refqual,
                   CASE WHEN {ko_lim} THEN 'limite' WHEN {ko_ref} THEN 'reference' END AS ko
            FROM result r WHERE {where}
        )
        SELECT r.referenceprel, r.valtraduite, r.rqana, r.qualitparam, r.unite, r.limitequal,
               r.refqual, r.ko, p.dateprel, p.inseecommuneprinc, p.nomcommuneprinc, p.cddept,
               p.cdreseau, p.ugelib
        FROM r JOIN (
            SELECT referenceprel, MIN(cdreseau) AS cdreseau, arg_min(ugelib, cdreseau) AS ugelib,
                   any_value(dateprel) AS dateprel, any_value(inseecommuneprinc) AS inseecommuneprinc,
                   any_value(nomcommuneprinc) AS nomcommuneprinc, any_value(cddept) AS cddept
            FROM plv WHERE referenceprel IN (SELECT referenceprel FROM r)
            GROUP BY referenceprel
        ) p USING (referenceprel)
        ORDER BY {order}
        LIMIT ?
    """
    with get_connection() as con:
        rows = con.execute(sql, p_lim + p_ref + params + [limit]).fetchall()
    return _rows_as_dicts(_PARAM_LIST_COLS, rows)


def count_analyses_parametre(info, filtres):
    where, params, _, _ = _parametre_where(info, filtres)
    with get_connection() as con:
        return con.execute(f"SELECT COUNT(*) FROM result r WHERE {where}", params).fetchone()[0]


def stats_parametre(info, filtres):
    """Indicateurs d'un paramètre sur le périmètre année / département
    (le filtre « dépassement » ne s'applique pas aux indicateurs)."""
    perimetre = {"annee": filtres.get("annee"), "cddept": filtres.get("cddept")}

    def compute():
        where, params, (ko_lim, p_lim), (ko_ref, p_ref) = _parametre_where(info, perimetre, False)
        with get_connection() as con:
            n, n_plv, n_val, vmin, med, vmax, n_lim, n_ref = con.execute(
                f"""
                SELECT COUNT(*), COUNT(DISTINCT r.referenceprel),
                       COUNT(r.valtraduite) FILTER (WHERE COALESCE(r.qualitparam, '') <> 'O'),
                       MIN(r.valtraduite) FILTER (WHERE COALESCE(r.qualitparam, '') <> 'O'),
                       quantile_cont(r.valtraduite, 0.5) FILTER (WHERE COALESCE(r.qualitparam, '') <> 'O'),
                       MAX(r.valtraduite) FILTER (WHERE COALESCE(r.qualitparam, '') <> 'O'),
                       COUNT(*) FILTER (WHERE {ko_lim}), COUNT(*) FILTER (WHERE {ko_ref})
                FROM result r WHERE {where}
                """, p_lim + p_ref + params).fetchone()
            communes, communes_ko = con.execute(
                f"""
                SELECT COUNT(DISTINCT p.inseecommuneprinc),
                       COUNT(DISTINCT p.inseecommuneprinc) FILTER (WHERE p.referenceprel IN (
                           SELECT r.referenceprel FROM result r WHERE {where} AND {ko_lim}))
                FROM plv p
                WHERE p.referenceprel IN (SELECT r.referenceprel FROM result r WHERE {where})
                """, params + p_lim + params).fetchone()
            depts_ko = []
            if n_lim and not perimetre["cddept"]:
                depts_ko = con.execute(
                    f"""
                    SELECT r.cddept, COUNT(*) AS n, COUNT(*) FILTER (WHERE {ko_lim}) AS ko
                    FROM result r WHERE {where}
                    GROUP BY r.cddept HAVING COUNT(*) FILTER (WHERE {ko_lim}) > 0
                    ORDER BY ko DESC, r.cddept LIMIT 5
                    """, p_lim + params + p_lim).fetchall()
        return {
            "nb_analyses": n, "nb_prelevements": n_plv, "nb_valeurs": n_val,
            "vmin": vmin, "mediane": med, "vmax": vmax,
            "nb_ko_limite": n_lim, "nb_ko_reference": n_ref,
            "pct_ko_limite": _pct(n_lim, n), "pct_ko_reference": _pct(n_ref, n),
            "nb_communes": communes, "nb_communes_ko": communes_ko,
            "departements_ko": [{"cddept": d, "n": tot, "ko": ko, "pct": _pct(ko, tot)}
                                for d, tot, ko in depts_ko],
        }
    return _cached(f"stats_parametre:{info['cdparametre']}:{perimetre['annee'] or ''}:"
                   f"{perimetre['cddept'] or ''}", compute)


def carte_parametre(info, annee=None):
    """Valeurs par département pour la carte choroplèthe : nombre d'analyses,
    dépassements (limite, référence) et médiane. Mis en cache."""
    def compute():
        where, params, (ko_lim, p_lim), (ko_ref, p_ref) = _parametre_where(
            info, {"annee": annee}, False)
        with get_connection() as con:
            rows = con.execute(
                f"""
                SELECT r.cddept, COUNT(*),
                       COUNT(*) FILTER (WHERE {ko_lim}), COUNT(*) FILTER (WHERE {ko_ref}),
                       quantile_cont(r.valtraduite, 0.5) FILTER (WHERE COALESCE(r.qualitparam, '') <> 'O')
                FROM result r WHERE {where} AND r.cddept IS NOT NULL
                GROUP BY r.cddept
                """, p_lim + p_ref + params).fetchall()
        return {
            d: {"n": n, "ko_limite": kl, "ko_reference": kr, "mediane": med,
                "pct_limite": _pct(kl, n), "pct_reference": _pct(kr, n)}
            for d, n, kl, kr, med in rows
        }
    return _cached(f"carte_parametre:{info['cdparametre']}:{annee or ''}", compute)


# --- Page publique « Indicateurs » ------------------------------------------

INDICATEUR_NATURES = {
    "": ("Toutes non-conformités (limites)", _LIMITES_NC),
    "bacterio": ("Bactériologiques", "plvconformitebacterio = 'N'"),
    "chimique": ("Physico-chimiques", "plvconformitechimique = 'N'"),
}
# Volumes minimaux pour qu'un taux ait du sens dans un classement.
INDICATEUR_MIN = {"departement": 200, "commune": 20, "distributeur": 300, "reseau": 20}

# Bornes des limites de qualité, extraites du texte (ex. ">=6,5 et <=9 unité pH").
_BORNE_MAX_SQL = ("TRY_CAST(REPLACE(REGEXP_EXTRACT(r.limitequal, '<=?\\s*([0-9]+(?:[.,][0-9]+)?)', 1),"
                  " ',', '.') AS DOUBLE)")
_BORNE_MIN_SQL = ("TRY_CAST(REPLACE(REGEXP_EXTRACT(r.limitequal, '>=?\\s*([0-9]+(?:[.,][0-9]+)?)', 1),"
                  " ',', '.') AS DOUBLE)")


def indicateurs(annee=None, nature=""):
    """Classements des non-conformités aux limites de qualité.

    Un prélèvement figure une fois par réseau dans plv : on raisonne par
    referenceprel distinct (sauf pour le classement des réseaux)."""
    if nature not in INDICATEUR_NATURES:
        nature = ""
    return _cached(f"indicateurs:{annee or 'tout'}:{nature}",
                   lambda: _calcul_indicateurs(annee, nature))


def _calcul_indicateurs(annee, nature):
    nc_sql = INDICATEUR_NATURES[nature][1]
    where, params = ("annee = ?", [annee]) if annee else ("annee IS NOT NULL", [])
    base = f"""
        WITH p AS (
            SELECT referenceprel,
                   ANY_VALUE(inseecommuneprinc) AS insee, ANY_VALUE(nomcommuneprinc) AS nom,
                   ANY_VALUE(cddept) AS dept, ANY_VALUE(annee) AS annee,
                   ANY_VALUE(distrlib) AS distr,
                   BOOL_OR({nc_sql}) AS nc,
                   BOOL_OR(plvconformitebacterio = 'N') AS nc_bact,
                   BOOL_OR(plvconformitechimique = 'N') AS nc_chim,
                   BOOL_OR({_REF_NC}) AS ref
            FROM plv WHERE {where} GROUP BY referenceprel
        )"""
    m = INDICATEUR_MIN
    with get_connection() as con:
        def q(sql, extra=()):
            return con.execute(base + sql, params + list(extra)).fetchall()

        (n, nc, bact, chim, ref, communes, communes_nc) = q("""
            SELECT COUNT(*), COUNT(*) FILTER (WHERE nc), COUNT(*) FILTER (WHERE nc_bact),
                   COUNT(*) FILTER (WHERE nc_chim), COUNT(*) FILTER (WHERE ref),
                   COUNT(DISTINCT insee), COUNT(DISTINCT insee) FILTER (WHERE nc)
            FROM p""")[0]
        par_annee = q("""
            SELECT annee, COUNT(*), COUNT(*) FILTER (WHERE nc), COUNT(*) FILTER (WHERE nc_bact),
                   COUNT(*) FILTER (WHERE nc_chim), COUNT(DISTINCT insee) FILTER (WHERE nc)
            FROM p GROUP BY annee ORDER BY annee""")
        departements = q("""
            SELECT dept, COUNT(*) AS n, COUNT(*) FILTER (WHERE nc) AS k,
                   COUNT(DISTINCT insee) FILTER (WHERE nc) AS c
            FROM p WHERE dept IS NOT NULL GROUP BY dept HAVING COUNT(*) >= ?
            ORDER BY k * 1.0 / n DESC, k DESC LIMIT 10""", [m["departement"]])
        communes_top = q("""
            SELECT insee, ANY_VALUE(nom), ANY_VALUE(dept), COUNT(*) AS n,
                   COUNT(*) FILTER (WHERE nc) AS k,
                   LIST(DISTINCT annee ORDER BY annee) FILTER (WHERE nc)
            FROM p WHERE insee IS NOT NULL GROUP BY insee
            HAVING COUNT(*) >= ? AND COUNT(*) FILTER (WHERE nc) > 0
            ORDER BY k DESC, k * 1.0 / n DESC LIMIT 15""", [m["commune"]])
        nb_annees = len(par_annee)
        recurrentes = q("""
            SELECT COUNT(*) FROM (
                SELECT insee FROM p WHERE nc GROUP BY insee
                HAVING COUNT(DISTINCT annee) = ?)""", [nb_annees])[0][0] if nb_annees > 1 else None
        distributeurs = q("""
            SELECT distr, COUNT(*) AS n, COUNT(*) FILTER (WHERE nc) AS k
            FROM p WHERE distr IS NOT NULL GROUP BY distr HAVING COUNT(*) >= ?
            ORDER BY k * 1.0 / n DESC, k DESC LIMIT 10""", [m["distributeur"]])
        reseaux = con.execute(f"""
            SELECT cdreseau, ANY_VALUE(ugelib), ANY_VALUE(cddept),
                   COUNT(DISTINCT referenceprel) AS n,
                   COUNT(DISTINCT referenceprel) FILTER (WHERE {nc_sql}) AS k
            FROM plv WHERE {where} AND cdreseau IS NOT NULL GROUP BY cdreseau
            HAVING COUNT(DISTINCT referenceprel) >= ?
            ORDER BY k DESC, k * 1.0 / n DESC LIMIT 10""", params + [m["reseau"]]).fetchall()
        # Paramètres dont la valeur dépasse sa limite dans les prélèvements non conformes.
        parametres = con.execute(f"""
            WITH nc AS (SELECT DISTINCT referenceprel FROM plv WHERE {where} AND {nc_sql})
            SELECT r.cdparametre, ANY_VALUE(r.libminparametre),
                   COUNT(DISTINCT r.referenceprel) AS k
            FROM result r JOIN nc USING (referenceprel)
            WHERE r.limitequal IS NOT NULL AND r.valtraduite IS NOT NULL
              AND COALESCE(r.qualitparam, '') <> 'O'
              AND (r.valtraduite > {_BORNE_MAX_SQL} OR r.valtraduite < {_BORNE_MIN_SQL})
            GROUP BY r.cdparametre ORDER BY k DESC LIMIT 10""", params).fetchall()

    return {
        "prelevements": n, "non_conformes": nc, "taux": _pct(nc, n),
        "bacterio": bact, "taux_bacterio": _pct(bact, n),
        "chimique": chim, "taux_chimique": _pct(chim, n),
        "references": ref, "taux_references": _pct(ref, n),
        "communes": communes, "communes_nc": communes_nc,
        "taux_communes": _pct(communes_nc, communes),
        "communes_recurrentes": recurrentes, "nb_annees": nb_annees,
        "par_annee": [
            {"annee": a, "prelevements": t, "non_conformes": k, "taux": _pct(k, t),
             "taux_bacterio": _pct(b, t), "taux_chimique": _pct(c, t), "communes_nc": cn}
            for a, t, k, b, c, cn in par_annee],
        "departements": [
            {"cddept": d, "prelevements": t, "non_conformes": k, "taux": _pct(k, t), "communes_nc": c}
            for d, t, k, c in departements],
        "communes_top": [
            {"insee": i, "nom": nm, "cddept": d, "prelevements": t, "non_conformes": k,
             "taux": _pct(k, t), "annees": list(a or [])}
            for i, nm, d, t, k, a in communes_top],
        "distributeurs": [
            {"nom": d, "prelevements": t, "non_conformes": k, "taux": _pct(k, t)}
            for d, t, k in distributeurs],
        "reseaux": [
            {"cdreseau": c, "ugelib": u, "cddept": d, "prelevements": t, "non_conformes": k,
             "taux": _pct(k, t)}
            for c, u, d, t, k in reseaux],
        "parametres": [
            {"cdparametre": c, "libelle": lib, "prelevements": k, "part": _pct(k, nc)}
            for c, lib, k in parametres],
    }
