import math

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
CHART_PARAMETRES = {
    "1302": "pH",
    "1398": "Chlore libre",
    "1399": "Chlore total",
}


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
    exact case-insensitive match on the name - so a search for "CHAURAY"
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


def _plv_commune_where(cdreseaux, insee_codes, annee=None):
    """`insee_codes` restricts to prélèvements whose principal commune
    (inseecommuneprinc) is one of these communes - a réseau/UDI can serve
    several communes, but the commune search should only surface that
    commune's own prélèvements, not its neighbours on the same network.
    On filtre sur le code Insee et non sur le nom, pour ne pas mélanger des
    communes homonymes."""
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
    return " AND ".join(where), params


def search_plv_by_reseaux(cdreseaux, annee=None, insee_codes=None, limit=500):
    if not cdreseaux:
        return []
    where_sql, params = _plv_commune_where(cdreseaux, insee_codes, annee)
    col_list = ", ".join(_PLV_LIST_COLS)
    with get_connection() as con:
        rows = con.execute(
            f"SELECT {col_list} FROM plv WHERE {where_sql} "
            f"ORDER BY dateprel DESC LIMIT ?",
            params + [limit],
        ).fetchall()
    return _rows_as_dicts(_PLV_LIST_COLS, rows)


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


def search_plv_by_reseau_text(text, annee=None, limit=500):
    if len(text) < RESEAU_SEARCH_MIN_LENGTH:
        return []
    where = ["(cdreseau ILIKE ? OR ugelib ILIKE ? OR distrlib ILIKE ?)"]
    params = [f"%{text}%", f"%{text}%", f"%{text}%"]
    if annee:
        where.append("annee = ?")
        params.append(annee)
    col_list = ", ".join(_PLV_LIST_COLS)
    with get_connection() as con:
        rows = con.execute(
            f"SELECT {col_list} FROM plv WHERE {' AND '.join(where)} "
            f"ORDER BY dateprel DESC LIMIT ?",
            params + [limit],
        ).fetchall()
    return _rows_as_dicts(_PLV_LIST_COLS, rows)


def get_prelevement(referenceprel):
    plv_col_list = ", ".join(_PLV_DETAIL_COLS)
    result_col_list = ", ".join(_RESULT_DETAIL_COLS)
    with get_connection() as con:
        plv_row = con.execute(
            f"SELECT {plv_col_list} FROM plv WHERE referenceprel = ? LIMIT 1",
            [referenceprel],
        ).fetchone()
        result_rows = con.execute(
            f"SELECT {result_col_list} FROM result WHERE referenceprel = ? "
            f"ORDER BY libwebparametre",
            [referenceprel],
        ).fetchall()

    plv = dict(zip(_PLV_DETAIL_COLS, plv_row)) if plv_row else None
    results = _rows_as_dicts(_RESULT_DETAIL_COLS, result_rows)
    return plv, results


_SERIE_COLS = ["dateprel", "valtraduite", "cdunitereferencesiseeaux", "nomcommuneprinc", "cddept"]


def get_parametre_serie(inseecommune, cdparametre):
    """Chronological (dateprel, valtraduite) series for one parameter, across
    every prélèvement whose principal commune is `inseecommune` - used for
    the front office parameter trend chart."""
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT p.dateprel, r.valtraduite, r.cdunitereferencesiseeaux, p.nomcommuneprinc, p.cddept
            FROM plv p JOIN result r ON r.referenceprel = p.referenceprel
            WHERE p.inseecommuneprinc = ? AND r.cdparametre = ? AND r.valtraduite IS NOT NULL
            ORDER BY p.dateprel
            """,
            [inseecommune, cdparametre],
        ).fetchall()
    return _rows_as_dicts(_SERIE_COLS, rows)


_BOXPLOT_COLS = ["annee", "vmin", "q1", "median", "q3", "vmax", "n"]


def _boxplot_where(cdparametre, scope, value):
    where = ["r.cdparametre = ?", "r.valtraduite IS NOT NULL", "p.dateprel IS NOT NULL"]
    params = [cdparametre]
    if scope == "commune":
        where.append("p.inseecommuneprinc = ?")
        params.append(value)
    elif scope == "departement":
        where.append("p.cddept = ?")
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
            SELECT EXTRACT(YEAR FROM p.dateprel) AS annee_prel,
                   MIN(r.valtraduite), QUANTILE_CONT(r.valtraduite, 0.25),
                   MEDIAN(r.valtraduite), QUANTILE_CONT(r.valtraduite, 0.75),
                   MAX(r.valtraduite), COUNT(*)
            FROM plv p JOIN result r ON r.referenceprel = p.referenceprel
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
                    SELECT r.valtraduite AS v, EXTRACT(YEAR FROM p.dateprel) AS annee_prel
                    FROM plv p JOIN result r ON r.referenceprel = p.referenceprel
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
    key = f"waterdata:boxplot:v{_data_version()}:{cdparametre}:{scope}:{value or ''}"
    stats = cache.get(key)
    if stats is None:
        stats = get_parametre_boxplot(cdparametre, scope, value)
        cache.set(key, stats, _BOXPLOT_CACHE_SECONDS)
    return stats
