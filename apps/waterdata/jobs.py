"""Traitements data.gouv.fr lancés depuis le back office, exécutés en
arrière-plan par la commande `import_datagouv` (et jamais dans la requête
web : un téléchargement + import prend de 30 s à plusieurs minutes).

- Un seul traitement à la fois : verrou `flock` sur DATA/FICHIERS/.datagouv-job.lock,
  pris par la vue puis transmis au processus enfant (pas de fenêtre de
  concurrence entre deux clics). La ligne de commande prend le même verrou.
  Le verrou est libéré automatiquement si le processus meurt.
- L'avancement est écrit dans DATA/FICHIERS/.datagouv-job.json (écriture
  atomique), lu par l'écran de suivi.
"""

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from django.conf import settings

LOCK_FD_ENV = "DATAGOUV_LOCK_FD"
ACTIONS = {"telecharger": "Télécharger et importer", "importer": "Importer les fichiers locaux"}
MAX_LOG_LINES = 200


class JobBusy(Exception):
    pass


def _base():
    base = Path(settings.DATA_FICHIERS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    return base


def lock_path():
    return _base() / ".datagouv-job.lock"


def status_path():
    return _base() / ".datagouv-job.json"


def log_path():
    return _base() / ".datagouv-job.log"


def acquire_lock():
    """Prend le verrou (non bloquant). Renvoie le descripteur, à garder
    ouvert tant que le traitement dure. Lève JobBusy si déjà pris."""
    fd = os.open(lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise JobBusy("Un traitement data.gouv.fr est déjà en cours.")
    return fd


def is_running():
    try:
        fd = acquire_lock()
    except JobBusy:
        return True
    os.close(fd)
    return False


def read_status():
    try:
        data = json.loads(status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    running = is_running()
    if data.get("status") == "en_cours" and not running:
        # Processus disparu sans avoir pu écrire sa fin (arrêt brutal).
        data["status"] = "echec"
        data["error"] = data.get("error") or "Le traitement s'est arrêté de façon inattendue."
    data["running"] = running
    return data


def _write_status(data):
    path = status_path()
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def parse_plan(text):
    """'2024:telecharger,2023:importer' -> [(2024, 'telecharger'), (2023, 'importer')]"""
    plan = []
    for item in filter(None, (p.strip() for p in text.split(","))):
        year, _, action = item.partition(":")
        if not year.isdigit() or action not in ACTIONS:
            raise ValueError(f"Élément de plan invalide : {item!r}")
        plan.append((int(year), action))
    return plan


def start(plan, user):
    """Lance un traitement en arrière-plan. `plan` : [(année, action)]."""
    if not plan:
        raise ValueError("Aucune année sélectionnée.")
    fd = acquire_lock()
    try:
        job_id = uuid.uuid4().hex[:12]
        plan_text = ",".join(f"{y}:{a}" for y, a in plan)
        _write_status({
            "id": job_id, "status": "en_cours", "user": str(user),
            "plan": [{"year": y, "action": a, "action_label": ACTIONS[a], "state": "en_attente"}
                     for y, a in plan],
            "step": "demarrage", "step_label": "Démarrage…", "current_year": None,
            "received": 0, "total": None, "log": [], "error": None,
            "started_at": time.time(), "finished_at": None, "pid": None,
        })
        cmd = [sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "import_datagouv",
               "--plan", plan_text, "--suivi", job_id]
        env = {**os.environ, LOCK_FD_ENV: str(fd)}
        with open(log_path(), "ab") as log:
            proc = subprocess.Popen(
                cmd, cwd=settings.BASE_DIR, env=env, pass_fds=(fd,),
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True,  # survit au rechargement du serveur
            )
        data = json.loads(status_path().read_text(encoding="utf-8"))
        if data.get("id") == job_id and data.get("pid") is None:
            data["pid"] = proc.pid
            _write_status(data)
        return job_id
    finally:
        # Le processus enfant garde sa copie du descripteur : le verrou
        # reste pris jusqu'à la fin du traitement.
        os.close(fd)


def acknowledge(job_id, user):
    """Masque le résultat d'un traitement terminé une fois qu'il a été lu."""
    data = read_status()
    if not data or data.get("running") or data.get("id") != job_id:
        return False
    data.pop("running", None)
    data["acquitte_par"] = str(user)
    data["acquitte_le"] = time.time()
    _write_status(data)
    return True


def cancel():
    """Demande l'arrêt du traitement en cours (SIGINT : téléchargement
    interrompu, transaction DuckDB annulée)."""
    data = read_status()
    if not data or not data.get("running") or not data.get("pid"):
        return False
    try:
        os.killpg(data["pid"], signal.SIGINT)
    except ProcessLookupError:
        return False
    return True


class Reporter:
    """Écrit l'avancement du traitement (côté processus enfant)."""

    def __init__(self, job_id=None, stdout=None):
        self.job_id = job_id
        self.stdout = stdout
        self.data = None
        self._last_write = 0.0
        if job_id:
            try:
                data = json.loads(status_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if data.get("id") == job_id:
                self.data = data
                self.data["pid"] = os.getpid()
                self._flush(force=True)

    def _flush(self, force=False):
        if self.data is None:
            return
        now = time.monotonic()
        if force or now - self._last_write >= 1:
            self._last_write = now
            _write_status(self.data)

    def log(self, message, level="info"):
        if self.stdout:
            self.stdout(message)
        if self.data is not None:
            self.data["log"].append({"t": time.time(), "level": level, "msg": message})
            del self.data["log"][:-MAX_LOG_LINES]
            self._flush(force=True)

    def _plan_item(self, year):
        if self.data is None:
            return None
        return next((p for p in self.data["plan"] if p["year"] == year), None)

    def year_state(self, year, state):
        item = self._plan_item(year)
        if item:
            item["state"] = state
            self._flush(force=True)

    def step(self, year, step, label):
        if self.data is not None:
            self.data.update(current_year=year, step=step, step_label=label, received=0, total=None)
            self._flush(force=True)

    def progress(self, received, total):
        if self.data is not None:
            self.data.update(received=received, total=total)
            self._flush()

    def finish(self, status, error=None):
        if self.data is not None:
            self.data.update(status=status, error=error, finished_at=time.time(),
                             step="termine", step_label="Terminé")
            self._flush(force=True)
