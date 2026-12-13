"""Table definitions for the 3 SISE-Eaux annual files, loaded into DuckDB.

Column names and the CdReseau / ReferencePrel join keys come from the
official documentation (DATA/SPECS/eau-distrib-documentation.pdf):
UDI_COM.cdreseau -> PLV.cdreseau, PLV.referenceprel -> RESULT.referenceprel.

Every column is stored as VARCHAR except `valtraduite` (DOUBLE) and
`dateprel` (DATE) - this avoids DuckDB's CSV type auto-detection tripping
over fields like `casparam` ("7429-90-5") that look numeric but aren't.
Each table also gets an `annee` column, set at import time, used to scope
filtering, browsing and purges to a single year.
"""

TABLES = {
    "udi_com": {
        "label": "UDI_COM (communes / réseaux)",
        "file_glob": "DIS_COM_UDI_*.txt",
        "columns": [
            ("inseecommune", "VARCHAR", "Code Insee commune"),
            ("nomcommune", "VARCHAR", "Commune"),
            ("quartier", "VARCHAR", "Quartier"),
            ("cdreseau", "VARCHAR", "Code réseau"),
            ("nomreseau", "VARCHAR", "Nom du réseau"),
            ("debutalim", "VARCHAR", "Début d'alimentation"),
        ],
    },
    "plv": {
        "label": "PLV (prélèvements)",
        "file_glob": "DIS_PLV_*.txt",
        "columns": [
            ("cddept", "VARCHAR", "Département"),
            ("cdreseau", "VARCHAR", "Code réseau"),
            ("inseecommuneprinc", "VARCHAR", "Commune (Insee)"),
            ("nomcommuneprinc", "VARCHAR", "Commune"),
            ("cdreseauamont", "VARCHAR", "Réseau amont"),
            ("nomreseauamont", "VARCHAR", "Nom réseau amont"),
            ("pourcentdebit", "VARCHAR", "% débit amont"),
            ("referenceprel", "VARCHAR", "Référence prélèvement"),
            ("dateprel", "DATE", "Date du prélèvement"),
            ("heureprel", "VARCHAR", "Heure du prélèvement"),
            ("conclusionprel", "VARCHAR", "Conclusion sanitaire"),
            ("ugelib", "VARCHAR", "Unité de gestion"),
            ("distrlib", "VARCHAR", "Distributeur"),
            ("moalib", "VARCHAR", "Maître d'ouvrage"),
            ("plvconformitebacterio", "VARCHAR", "Conformité bactério. (limites)"),
            ("plvconformitechimique", "VARCHAR", "Conformité chimique (limites)"),
            ("plvconformitereferencebact", "VARCHAR", "Conformité bactério. (références)"),
            ("plvconformitereferencechim", "VARCHAR", "Conformité chimique (références)"),
        ],
    },
    "result": {
        "label": "RESULT (résultats d'analyses)",
        "file_glob": "DIS_RESULT_*.txt",
        "columns": [
            ("cddept", "VARCHAR", "Département"),
            ("referenceprel", "VARCHAR", "Référence prélèvement"),
            ("cdparametresiseeaux", "VARCHAR", "Code SISE-Eaux paramètre"),
            ("cdparametre", "VARCHAR", "Code SANDRE paramètre"),
            ("libmajparametre", "VARCHAR", "Paramètre (majuscules)"),
            ("libminparametre", "VARCHAR", "Paramètre"),
            ("libwebparametre", "VARCHAR", "Paramètre (grand public)"),
            ("qualitparam", "VARCHAR", "Qualitatif (O/N)"),
            ("insituana", "VARCHAR", "Terrain / Laboratoire"),
            ("rqana", "VARCHAR", "Résultat"),
            ("cdunitereferencesiseeaux", "VARCHAR", "Unité"),
            ("cdunitereference", "VARCHAR", "Code SANDRE unité"),
            ("limitequal", "VARCHAR", "Limite(s) de qualité"),
            ("refqual", "VARCHAR", "Référence(s) de qualité"),
            ("valtraduite", "DOUBLE", "Valeur traduite"),
            ("casparam", "VARCHAR", "Code CAS"),
            ("referenceanl", "VARCHAR", "Référence analyse labo"),
        ],
    },
}


# UDI_COM is a commune<->réseau mapping, not a dated event log like PLV/RESULT,
# so it is not year-scoped: importing it replaces the whole table rather than
# just one year's rows, and it has no `annee` column.
YEAR_SCOPED_TABLES = [key for key in TABLES if key != "udi_com"]

for _key in YEAR_SCOPED_TABLES:
    TABLES[_key]["columns"].append(("annee", "INTEGER", "Année"))


def ensure_schema(con):
    for table, meta in TABLES.items():
        cols_sql = ", ".join(f'"{col}" {coltype}' for col, coltype, _ in meta["columns"])
        con.execute(f'CREATE TABLE IF NOT EXISTS {table} ({cols_sql})')
