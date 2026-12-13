import duckdb
from django.conf import settings

from . import schema
from .duckdb_conn import get_connection

UDI_COM_KEY_COLS = ("inseecommune", "quartier", "cdreseau")


class IngestionError(Exception):
    pass


def list_years_on_disk():
    base = settings.DATA_FICHIERS_DIR
    if not base.exists():
        return []
    return sorted(
        (int(entry.name) for entry in base.iterdir() if entry.is_dir() and entry.name.isdigit()),
        reverse=True,
    )


def _resolve_file(year, file_glob):
    year_dir = settings.DATA_FICHIERS_DIR / str(year)
    matches = sorted(year_dir.glob(file_glob))
    if not matches:
        raise IngestionError(f"Aucun fichier {file_glob} trouvé pour {year} dans {year_dir}")
    if len(matches) > 1:
        noms = ", ".join(m.name for m in matches)
        raise IngestionError(f"Plusieurs fichiers {file_glob} trouvés pour {year} : {noms}")
    return matches[0]


def import_year(year):
    """Ingest PLV and RESULT for `year` into DuckDB - both are year-scoped
    dated event logs, so re-importing a year is safe: existing rows for that
    year are deleted before the fresh data is inserted.

    UDI_COM is not handled here: its rows are normally stable from year to
    year, so new/changed rows are reviewed and applied one at a time instead
    (see diff_udi_com / apply_udi_com_row below).
    """
    # Résolution des fichiers avant toute écriture : une année incomplète
    # (fichier RESULT manquant…) ne doit rien supprimer.
    paths = {table: _resolve_file(year, schema.TABLES[table]["file_glob"])
             for table in schema.YEAR_SCOPED_TABLES}
    counts = {}
    with get_connection() as con:
        # Une seule transaction pour PLV et RESULT : en cas d'erreur
        # (fichier corrompu, disque plein, arrêt du processus…), l'année
        # déjà en base est conservée intacte et les deux tables restent
        # cohérentes entre elles.
        con.execute("BEGIN TRANSACTION")
        try:
            for table in schema.YEAR_SCOPED_TABLES:
                meta = schema.TABLES[table]
                select_exprs = []
                for col, coltype, _ in meta["columns"]:
                    if col == "annee":
                        continue
                    if coltype in ("DOUBLE", "DATE", "INTEGER"):
                        select_exprs.append(f'TRY_CAST("{col}" AS {coltype}) AS "{col}"')
                    else:
                        select_exprs.append(f'"{col}"')
                select_sql = ", ".join(select_exprs)
                path_literal = str(paths[table]).replace("'", "''")

                con.execute(f"DELETE FROM {table} WHERE annee = ?", [year])
                con.execute(
                    f"""
                    INSERT INTO {table}
                    SELECT {select_sql}, ? AS annee
                    FROM read_csv('{path_literal}', all_varchar=True, header=True, delim=',')
                    """,
                    [year],
                )
                counts[table] = con.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE annee = ?", [year]
                ).fetchone()[0]
            con.execute("COMMIT")
        except duckdb.Error as exc:
            con.execute("ROLLBACK")
            raise IngestionError(f"échec de lecture ou d'écriture, aucune donnée modifiée ({exc})") from exc
        except BaseException:
            con.execute("ROLLBACK")
            raise
    from .datagouv import mark_imported
    from .query import invalidate_cache
    mark_imported(year)
    invalidate_cache()
    return counts


def _read_udi_com_file(year):
    path = _resolve_file(year, schema.TABLES["udi_com"]["file_glob"])
    path_literal = str(path).replace("'", "''")
    cols = [c for c, _, _ in schema.TABLES["udi_com"]["columns"]]
    col_list = ", ".join(f'"{c}"' for c in cols)
    with get_connection() as con:
        rows = con.execute(
            f"SELECT {col_list} FROM read_csv('{path_literal}', all_varchar=True, header=True, delim=',')"
        ).fetchall()
    return cols, [dict(zip(cols, row)) for row in rows]


def diff_udi_com(year):
    """Compare the year's UDI_COM file against what's already in DuckDB.

    UDI_COM rows are normally identical from one year to the next, so
    instead of blindly replacing the table, only new or changed rows
    (keyed by inseecommune+quartier+cdreseau) are surfaced for review, to be
    applied one at a time from the back office.

    The key isn't always unique in the source file itself (a handful of
    communes have two rows for the same commune/quartier/réseau with a
    different `debutalim`, presumably a re-connection at a later date), so
    a row only counts as "modifié" when no existing row shares its key AND
    its full content - not just when some row with that key differs.
    """
    cols, incoming_rows = _read_udi_com_file(year)

    with get_connection() as con:
        existing_rows = con.execute(f'SELECT {", ".join(cols)} FROM udi_com').fetchall()

    existing_by_key = {}
    for row in existing_rows:
        record = dict(zip(cols, row))
        key = tuple(record[k] for k in UDI_COM_KEY_COLS)
        existing_by_key.setdefault(key, []).append(record)

    diffs = []
    for record in incoming_rows:
        key = tuple(record[k] for k in UDI_COM_KEY_COLS)
        candidates = existing_by_key.get(key)
        if not candidates:
            diffs.append(
                {"status": "nouveau", "incoming": record, "existing": None, "changed_fields": []}
            )
            continue
        if any(all(record[c] == cand[c] for c in cols) for cand in candidates):
            continue  # already present as-is
        existing = candidates[0]
        changed = [c for c in cols if c not in UDI_COM_KEY_COLS and record[c] != existing[c]]
        diffs.append(
            {"status": "modifie", "incoming": record, "existing": existing, "changed_fields": changed}
        )
    return diffs


def _replace_udi_com_keys(con, cols, rows_by_key):
    """Remplace, pour chaque clé (inseecommune, quartier, cdreseau), toutes
    les lignes en base par les lignes du fichier source. Une clé peut avoir
    plusieurs lignes (dates `debutalim` différentes) : un simple UPDATE les
    écraserait toutes avec les mêmes valeurs."""
    placeholders = ", ".join("?" for _ in cols)
    col_list = ", ".join(cols)
    for key, rows in rows_by_key.items():
        con.execute(
            "DELETE FROM udi_com WHERE inseecommune IS NOT DISTINCT FROM ? "
            "AND quartier IS NOT DISTINCT FROM ? AND cdreseau IS NOT DISTINCT FROM ?",
            list(key),
        )
        con.executemany(
            f"INSERT INTO udi_com ({col_list}) VALUES ({placeholders})",
            [[r[c] for c in cols] for r in rows],
        )


def _apply_keys(year, keys):
    cols, incoming_rows = _read_udi_com_file(year)
    wanted = set(keys)
    rows_by_key = {}
    for r in incoming_rows:
        key = tuple(r[k] for k in UDI_COM_KEY_COLS)
        if key in wanted:
            rows_by_key.setdefault(key, []).append(r)
    if not rows_by_key:
        raise IngestionError("Ligne introuvable dans le fichier source pour cette année.")
    with get_connection() as con:
        con.execute("BEGIN TRANSACTION")
        try:
            _replace_udi_com_keys(con, cols, rows_by_key)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    from .query import invalidate_cache
    invalidate_cache()
    return rows_by_key


def apply_udi_com_row(year, inseecommune, quartier, cdreseau):
    """Re-reads the matching row(s) from the source file (authoritative) and
    inserts or replaces them in DuckDB."""
    key = (inseecommune, quartier, cdreseau)
    rows_by_key = _apply_keys(year, [key])
    return rows_by_key[key][0]


def apply_all_udi_com(year):
    """Applique d'un coup toutes les différences (nouveaux + modifiés)
    détectées par diff_udi_com. Renvoie le nombre de clés traitées."""
    keys = {tuple(d["incoming"][k] for k in UDI_COM_KEY_COLS) for d in diff_udi_com(year)}
    if not keys:
        return 0
    return len(_apply_keys(year, keys))


# --- Synchronisation automatique d'UDI_COM ---------------------------------
#
# UDI_COM (correspondance communes <-> réseaux) n'est pas rattachée à une
# année : chaque fichier annuel en donne l'état à sa date. Appliquer les
# différences d'une année ANCIENNE après une année récente réécrirait des
# informations à jour (nom de réseau, date de début d'alimentation) avec des
# valeurs périmées. Règle appliquée automatiquement après chaque import :
#
# - année la plus récente importée (ou plus récente que la référence) :
#   toutes les différences sont appliquées (ajouts + mises à jour), et elle
#   devient l'année de référence ;
# - année plus ancienne : seules les lignes absentes sont ajoutées
#   (communes fusionnées depuis, anciens réseaux…), rien n'est modifié ;
# - rien n'est jamais supprimé, pour que les prélèvements historiques
#   restent retrouvables par commune.

_META_REFERENCE_KEY = "udi_com_annee_reference"


def _ensure_meta(con):
    con.execute("CREATE TABLE IF NOT EXISTS meta (cle VARCHAR PRIMARY KEY, valeur VARCHAR)")


def get_udi_com_reference_year():
    with get_connection() as con:
        _ensure_meta(con)
        row = con.execute("SELECT valeur FROM meta WHERE cle = ?", [_META_REFERENCE_KEY]).fetchone()
    return int(row[0]) if row and row[0] and row[0].isdigit() else None


def _set_udi_com_reference_year(year):
    with get_connection() as con:
        _ensure_meta(con)
        con.execute("DELETE FROM meta WHERE cle = ?", [_META_REFERENCE_KEY])
        con.execute("INSERT INTO meta VALUES (?, ?)", [_META_REFERENCE_KEY, str(year)])


def sync_udi_com(year):
    """Applique la règle ci-dessus pour `year`. Renvoie un dict :
    {"ajouts", "mises_a_jour", "ignores", "reference", "annee_reference"}."""
    reference = get_udi_com_reference_year()
    is_reference = reference is None or year >= reference
    diffs = diff_udi_com(year)
    new_keys = {tuple(d["incoming"][k] for k in UDI_COM_KEY_COLS)
                for d in diffs if d["status"] == "nouveau"}
    changed_keys = {tuple(d["incoming"][k] for k in UDI_COM_KEY_COLS)
                    for d in diffs if d["status"] == "modifie"}
    keys = new_keys | changed_keys if is_reference else new_keys
    if keys:
        _apply_keys(year, keys)
    if is_reference:
        _set_udi_com_reference_year(year)
    return {
        "ajouts": len(new_keys),
        "mises_a_jour": len(changed_keys) if is_reference else 0,
        "ignores": 0 if is_reference else len(changed_keys),
        "reference": is_reference,
        "annee_reference": year if is_reference else reference,
    }


def describe_udi_com_sync(year, result):
    """Phrase lisible résumant une synchronisation UDI_COM."""
    parts = [f"{result['ajouts']} commune(s)/réseau(x) ajouté(s)"]
    if result["reference"]:
        parts.append(f"{result['mises_a_jour']} mis à jour")
        return (f"UDI_COM synchronisée sur {year} (année de référence) : " + ", ".join(parts) + ".")
    msg = f"UDI_COM : {parts[0]} depuis {year}"
    if result["ignores"]:
        msg += (f" ; {result['ignores']} ligne(s) plus anciennes que la référence "
                f"{result['annee_reference']} ignorée(s), comme prévu")
    return msg + "."
