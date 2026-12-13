"""Récupération des fichiers annuels SISE-Eaux depuis data.gouv.fr.

Jeu de données : « Résultats du contrôle sanitaire de l'eau distribuée
commune par commune » (Ministère chargé de la santé). Chaque année est
publiée sous forme d'une archive `dis-AAAA.zip` contenant les 3 fichiers
DIS_COM_UDI_AAAA.txt, DIS_PLV_AAAA.txt et DIS_RESULT_AAAA.txt. Les archives
`dis-AAAA-dept.zip` (mêmes données découpées par département) sont ignorées.

L'état de chaque année téléchargée (identifiant de ressource, empreinte,
date de mise à jour) est conservé dans DATA/FICHIERS/AAAA/.datagouv.json,
ce qui permet de ne retélécharger que les années nouvelles ou republiées.
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

API_BASE = "https://www.data.gouv.fr/api/1"
DEFAULT_DATASET_ID = "5cf8d9ed8b4c4110294c841d"

# Seuls ces hôtes sont acceptés pour le téléchargement (l'URL vient de
# l'API : on ne suit pas aveuglément une adresse arbitraire).
ALLOWED_HOSTS = {"static.data.gouv.fr", "www.data.gouv.fr", "data.gouv.fr"}

USER_AGENT = "qualite-eau-import/1.0 (+https://www.data.gouv.fr)"
TIMEOUT = 60
CHUNK = 1024 * 1024

# Protection contre les archives piégées (zip bomb) : un fichier RESULT
# annuel fait ~2 Go décompressé, on laisse une large marge.
MAX_UNCOMPRESSED_BYTES = 15 * 1024 ** 3

_RESOURCE_RE = re.compile(r"^dis-(\d{4})\.zip$", re.IGNORECASE)
_MEMBER_RE = re.compile(r"^DIS_(COM_UDI|PLV|RESULT)_(\d{4})\.txt$")
_EXPECTED_KINDS = {"COM_UDI", "PLV", "RESULT"}

STATE_FILENAME = ".datagouv.json"


class DataGouvError(Exception):
    pass


@dataclass
class YearResource:
    year: int
    resource_id: str
    title: str
    url: str
    filesize: int | None
    checksum_type: str | None
    checksum: str | None
    last_modified: str

    def state(self):
        return {
            "resource_id": self.resource_id,
            "title": self.title,
            "url": self.url,
            "checksum_type": self.checksum_type,
            "checksum": self.checksum,
            "last_modified": self.last_modified,
        }


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def dataset_id():
    return getattr(settings, "DATAGOUV_DATASET_ID", DEFAULT_DATASET_ID)


def _check_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise DataGouvError(f"URL refusée (hôte ou protocole non autorisé) : {url}")


def _open(url):
    _check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    resp = urllib.request.urlopen(req, timeout=TIMEOUT)
    # Redirection éventuelle : l'URL finale doit rester sur un hôte autorisé.
    _check_url(resp.geturl())
    return resp


def list_remote_years():
    """Renvoie {année: YearResource} d'après l'API data.gouv.fr."""
    url = f"{API_BASE}/datasets/{dataset_id()}/"
    try:
        with _open(url) as resp:
            data = json.load(resp)
    except (OSError, ValueError) as exc:
        raise DataGouvError(f"API data.gouv.fr injoignable ou réponse invalide : {exc}") from exc

    years = {}
    for res in data.get("resources", []):
        match = _RESOURCE_RE.match(res.get("title") or "")
        if not match:
            continue
        year = int(match.group(1))
        checksum = res.get("checksum") or {}
        candidate = YearResource(
            year=year,
            resource_id=res["id"],
            title=res["title"],
            url=res["url"],
            filesize=res.get("filesize"),
            checksum_type=checksum.get("type"),
            checksum=checksum.get("value"),
            last_modified=res.get("last_modified") or "",
        )
        # En cas de doublon, on garde la ressource la plus récente.
        if year not in years or candidate.last_modified > years[year].last_modified:
            years[year] = candidate
    return dict(sorted(years.items()))


def year_dir(year):
    return Path(settings.DATA_FICHIERS_DIR) / str(year)


def read_local_state(year):
    path = year_dir(year) / STATE_FILENAME
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_local_state(year, state):
    path = year_dir(year) / STATE_FILENAME
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def mark_imported(year):
    """Note dans l'état local quelle version des fichiers a été importée en
    base (appelé après chaque import réussi, depuis l'écran ou la commande)."""
    state = read_local_state(year)
    if state is None:
        return
    state["imported_checksum"] = state.get("checksum")
    state["imported_last_modified"] = state.get("last_modified")
    state["imported_at"] = _now()
    _write_local_state(year, state)


def mark_purged(year):
    state = read_local_state(year)
    if state is None:
        return
    for key in ("imported_checksum", "imported_last_modified", "imported_at"):
        state.pop(key, None)
    _write_local_state(year, state)


def local_status(resource):
    """'absent', 'inconnu', 'a_jour' ou 'perime' pour l'année de `resource`."""
    state = read_local_state(resource.year)
    if state is None:
        has_files = any(year_dir(resource.year).glob("DIS_*_*.txt"))
        # Fichiers présents mais déposés à la main : on ne sait pas s'ils
        # correspondent à la version publiée.
        return "inconnu" if has_files else "absent"
    if resource.checksum and state.get("checksum") == resource.checksum:
        return "a_jour"
    if not resource.checksum and state.get("last_modified") == resource.last_modified:
        return "a_jour"
    return "perime"


def _hasher(checksum_type):
    if checksum_type in (None, ""):
        return None
    if checksum_type not in hashlib.algorithms_available:
        raise DataGouvError(f"Type d'empreinte inconnu : {checksum_type}")
    return hashlib.new(checksum_type)


def download(resource, dest, progress=None):
    """Télécharge l'archive dans `dest` en vérifiant taille et empreinte."""
    hasher = _hasher(resource.checksum_type)
    received = 0
    try:
        with _open(resource.url) as resp, open(dest, "wb") as out:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                received += len(chunk)
                if hasher:
                    hasher.update(chunk)
                if progress:
                    progress(received, resource.filesize)
    except OSError as exc:
        raise DataGouvError(f"Téléchargement interrompu : {exc}") from exc

    if resource.filesize and received != resource.filesize:
        raise DataGouvError(
            f"Taille inattendue : {received} octets reçus, {resource.filesize} annoncés."
        )
    if hasher and resource.checksum and hasher.hexdigest().lower() != resource.checksum.lower():
        raise DataGouvError("Empreinte invalide : le fichier téléchargé est corrompu ou altéré.")


def extract(year, zip_path):
    """Extrait les 3 fichiers attendus de l'archive dans DATA/FICHIERS/AAAA/.

    Seuls les noms DIS_(COM_UDI|PLV|RESULT)_AAAA.txt de l'année attendue
    sont acceptés (pas de chemin, pas de « .. ») ; la taille décompressée
    totale est plafonnée. Chaque fichier est écrit sous un nom temporaire
    puis remplacé atomiquement : un fichier à moitié écrit n'est jamais
    visible par l'import.
    """
    target = year_dir(year)
    target.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                match = _MEMBER_RE.match(info.filename)
                if not match or int(match.group(2)) != year:
                    raise DataGouvError(f"Fichier inattendu dans l'archive : {info.filename!r}")
                members[match.group(1)] = info
            missing = _EXPECTED_KINDS - members.keys()
            if missing:
                raise DataGouvError(f"Archive incomplète, manque : {', '.join(sorted(missing))}")
            total = sum(i.file_size for i in members.values())
            if total > MAX_UNCOMPRESSED_BYTES:
                raise DataGouvError(f"Archive trop volumineuse une fois décompressée ({total} octets).")

            # Marqueur « extraction en cours » : si le processus est
            # interrompu pendant les remplacements, l'année sera signalée
            # comme à retélécharger (mélange possible d'ancienne et de
            # nouvelle version).
            previous = read_local_state(year) or {}
            _write_local_state(year, {**previous, "extraction_en_cours": True})

            written = []
            for info in members.values():
                final = target / info.filename
                part = target / f".{info.filename}.part"
                with zf.open(info) as src, open(part, "wb") as out:
                    copied = 0
                    while True:
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        copied += len(chunk)
                        if copied > info.file_size:
                            raise DataGouvError(f"Taille réelle de {info.filename} supérieure à l'annonce.")
                        out.write(chunk)
                written.append((part, final))
            for part, final in written:
                os.replace(part, final)
            return {final.name: final.stat().st_size for _, final in written}
    except zipfile.BadZipFile as exc:
        raise DataGouvError(f"Archive ZIP invalide : {exc}") from exc
    finally:
        for leftover in target.glob(".DIS_*.part"):
            leftover.unlink(missing_ok=True)


def fetch_year(resource, keep_zip=False, progress=None, on_step=None):
    """Télécharge, vérifie et extrait une année. Renvoie {fichier: taille}."""
    base = Path(settings.DATA_FICHIERS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".dis-{resource.year}-", suffix=".zip.part", dir=base)
    os.close(fd)
    tmp_zip = Path(tmp_name)
    try:
        if on_step:
            on_step("telechargement")
        download(resource, tmp_zip, progress=progress)
        if on_step:
            on_step("extraction")
        files = extract(resource.year, tmp_zip)
        _write_local_state(resource.year, {
            **resource.state(),
            "files": files,
            "downloaded_at": _now(),
        })
        if keep_zip:
            shutil.move(tmp_zip, base / resource.title)
        return files
    finally:
        tmp_zip.unlink(missing_ok=True)


# --- Diagnostic par année ---------------------------------------------------

FILE_KINDS = {"COM_UDI": "udi_com", "PLV": "plv", "RESULT": "result"}
KIND_LABELS = {"COM_UDI": "communes / réseaux (UDI_COM)", "PLV": "prélèvements (PLV)",
               "RESULT": "résultats d'analyses (RESULT)"}

# Rapport taille décompressée / archive observé (~7) + base DuckDB : marge.
SPACE_FACTOR = 9


def expected_filename(kind, year):
    return f"DIS_{kind}_{year}.txt"


def _expected_columns(kind):
    from . import schema
    return {c for c, _, _ in schema.TABLES[FILE_KINDS[kind]]["columns"] if c != "annee"}


def check_local_files(year):
    """Contrôle rapide (sans tout relire) des 3 fichiers d'une année.

    Renvoie {kind: {"name", "present", "size", "problem"}} ; `problem` vaut
    None si le fichier semble correct.
    """
    state = read_local_state(year) or {}
    known_sizes = state.get("files") or {}
    result = {}
    for kind in FILE_KINDS:
        name = expected_filename(kind, year)
        path = year_dir(year) / name
        info = {"kind": kind, "label": KIND_LABELS[kind], "name": name,
                "present": path.is_file(), "size": None, "problem": None}
        if not info["present"]:
            info["problem"] = "manquant"
            result[kind] = info
            continue
        size = path.stat().st_size
        info["size"] = size
        if name in known_sizes and known_sizes[name] != size:
            info["problem"] = (f"taille différente de celle du téléchargement "
                               f"({size} octets au lieu de {known_sizes[name]}) : fichier tronqué ou modifié")
        else:
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    header = fh.readline().strip()
                    first_row = fh.readline().strip()
            except OSError as exc:
                info["problem"] = f"illisible ({exc})"
                header = first_row = ""
            if info["problem"] is None:
                columns = {c.strip().strip('"').lower() for c in header.split(",")}
                missing = _expected_columns(kind) - columns
                if not header:
                    info["problem"] = "fichier vide"
                elif missing:
                    info["problem"] = ("en-tête invalide, colonnes absentes : "
                                       + ", ".join(sorted(missing)[:5])
                                       + ("…" if len(missing) > 5 else ""))
                elif not first_row:
                    info["problem"] = "aucune ligne de données"
        result[kind] = info
    return result


def db_counts_by_year():
    """{année: {"plv": n, "result": n}} d'après DuckDB."""
    from .duckdb_conn import get_connection
    counts = {}
    with get_connection() as con:
        for table in ("plv", "result"):
            for annee, n in con.execute(
                f"SELECT annee, COUNT(*) FROM {table} WHERE annee IS NOT NULL GROUP BY annee"
            ).fetchall():
                counts.setdefault(annee, {"plv": 0, "result": 0})[table] = n
    return counts


def free_space():
    base = Path(settings.DATA_FICHIERS_DIR)
    probe = base if base.exists() else base.parent
    return shutil.disk_usage(probe).free


def needed_space(resource):
    return (resource.filesize or 300 * 1024 ** 2) * SPACE_FACTOR


def leftover_temp_files():
    base = Path(settings.DATA_FICHIERS_DIR)
    if not base.exists():
        return []
    found = list(base.glob(".dis-*.zip.part"))
    for d in base.iterdir():
        if d.is_dir() and d.name.isdigit():
            found += list(d.glob(".DIS_*.part"))
    return found


def cleanup_temp_files():
    for path in leftover_temp_files():
        path.unlink(missing_ok=True)


# Niveaux de gravité, du plus urgent au moins urgent (utilisés pour le tri,
# les couleurs et le bandeau de synthèse).
LEVELS = {
    "danger": "Erreur à corriger",
    "warning": "Mise à jour recommandée",
    "info": "À vérifier",
    "success": "À jour",
    "secondary": "Non utilisée",
}


def diagnose(remote, db_counts=None):
    """Diagnostic de chaque année publiée (et de celles présentes en base
    sans être publiées). Renvoie une liste de dicts triée par année
    décroissante, chacun avec : year, level, status, explanation, problems,
    action ('telecharger' | 'importer' | None), action_label, recommended.
    """
    if db_counts is None:
        db_counts = db_counts_by_year()
    tracked = set(db_counts)
    for year, res in remote.items():
        if local_status(res) != "absent":
            tracked.add(year)
    oldest_tracked = min(tracked) if tracked else (max(remote) if remote else None)

    rows = []
    for year in sorted(set(remote) | set(db_counts), reverse=True):
        res = remote.get(year)
        counts = db_counts.get(year, {"plv": 0, "result": 0})
        in_db = counts["plv"] > 0 or counts["result"] > 0
        state = read_local_state(year)
        files = check_local_files(year)
        present = [f for f in files.values() if f["present"]]
        broken = [f for f in files.values() if f["problem"] and f["present"]]
        missing = [f for f in files.values() if not f["present"]]
        row = {
            "year": year, "resource": res, "state": state, "files": list(files.values()),
            "db_plv": counts["plv"], "db_result": counts["result"], "in_db": in_db,
            "problems": [], "action": None, "action_label": "", "recommended": False,
        }

        def set_(level, status, explanation, action=None, action_label="", recommended=False):
            row.update(level=level, status=status, explanation=explanation, action=action,
                       action_label=action_label, recommended=recommended)

        if res is None:
            set_("info", "Non publiée sur data.gouv.fr",
                 "Cette année est en base mais n'apparaît plus dans le jeu de données "
                 "data.gouv.fr. Les données restent consultables ; vérifiez si elle a été retirée.")
            rows.append(row)
            continue

        remote_status = local_status(res)
        published = f"publiée le {res.last_modified[:10]}"

        if state and state.get("extraction_en_cours"):
            row["problems"].append("le dernier téléchargement a été interrompu pendant l'extraction")
            set_("danger", "Téléchargement interrompu",
                 "Les fichiers peuvent mélanger deux versions. Retéléchargez l'année.",
                 "telecharger", "Retélécharger", True)
        elif present and (broken or missing):
            row["problems"] = [f"{f['name']} : {f['problem']}" for f in broken + missing]
            set_("danger", "Fichiers erronés ou incomplets",
                 "Un ou plusieurs fichiers sont absents ou abîmés : l'année ne peut pas être "
                 "(ré)importée correctement. Retéléchargez la version officielle "
                 f"({published}).",
                 "telecharger", "Retélécharger", True)
        elif in_db and (counts["plv"] == 0 or counts["result"] == 0):
            row["problems"].append(
                f"en base : {counts['plv']} prélèvements, {counts['result']} résultats")
            set_("danger", "Import incomplet en base",
                 "Une des deux tables est vide pour cette année. "
                 + ("Réimportez les fichiers locaux." if not missing else "Retéléchargez puis réimportez."),
                 "importer" if not missing and remote_status == "a_jour" else "telecharger",
                 "Réimporter" if not missing and remote_status == "a_jour" else "Retélécharger et importer",
                 True)
        elif remote_status == "perime":
            set_("warning", "Nouvelle version disponible",
                 f"data.gouv.fr a republié cette année ({published}) depuis votre dernier "
                 f"téléchargement ({(state or {}).get('last_modified', '?')[:10]}). "
                 "Les corrections de la source ne seront visibles qu'après mise à jour.",
                 "telecharger", "Mettre à jour", True)
        elif remote_status == "inconnu":
            set_("info", "Version non vérifiable",
                 "Les fichiers ont été déposés à la main : impossible de savoir s'ils "
                 f"correspondent à la version publiée ({published}). Remplacez-les une fois par "
                 "la version officielle pour bénéficier du suivi des mises à jour.",
                 "telecharger", "Remplacer par la version officielle", True)
        elif remote_status == "absent" and not in_db:
            recommended = oldest_tracked is not None and year >= oldest_tracked
            set_("warning" if recommended else "secondary",
                 "Non téléchargée" if recommended else "Disponible",
                 ("Année récente publiée mais absente : téléchargez-la pour compléter le site."
                  if recommended else
                  "Année ancienne, non utilisée par le site. Ajoutez-la si vous voulez "
                  "élargir l'historique."),
                 "telecharger", "Télécharger et importer", recommended)
        elif remote_status == "absent" and in_db:
            set_("info", "Fichiers source absents",
                 "Les données sont en base mais les fichiers ont été supprimés du disque. "
                 "Ce n'est gênant que pour réimporter ou comparer UDI_COM ; l'origine de la "
                 "version en base ne peut pas être vérifiée.",
                 "telecharger", "Retélécharger", False)
        elif not in_db:
            set_("warning", "Téléchargée, non importée",
                 "Les fichiers officiels sont sur le disque mais pas encore chargés en base.",
                 "importer", "Importer", True)
        elif state and state.get("imported_checksum") not in (None, state.get("checksum")):
            set_("warning", "Base pas à jour",
                 "Les fichiers sur le disque sont plus récents que les données en base.",
                 "importer", "Réimporter", True)
        else:
            set_("success", "À jour",
                 f"Version officielle {published}, fichiers vérifiés et chargés en base.")

        if row["action"] == "telecharger":
            row["needed_space"] = needed_space(res)
        rows.append(row)
    return rows
