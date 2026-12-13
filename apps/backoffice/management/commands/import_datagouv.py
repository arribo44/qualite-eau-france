"""Télécharge depuis data.gouv.fr et importe dans DuckDB les fichiers annuels
du contrôle sanitaire de l'eau distribuée.

Exemples :
    manage.py import_datagouv --liste
    manage.py import_datagouv 2026             # une année précise
    manage.py import_datagouv --auto           # nouveautés et republications
    manage.py import_datagouv --auto --depuis 2022
    manage.py import_datagouv 2024 --import-seul   # réimporte les fichiers locaux

Utilisée aussi en arrière-plan par l'écran « Mises à jour data.gouv » du back
office (options --plan et --suivi).
"""

import logging
import os
import signal
import time

from django.core.management.base import BaseCommand, CommandError

from apps.waterdata import datagouv, ingestion, jobs
from apps.waterdata import purge as purge_mod

logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "absent": "non téléchargée",
    "a_jour": "à jour",
    "perime": "republiée depuis le dernier téléchargement",
    "inconnu": "fichiers présents, origine inconnue",
}


def _fmt_size(n):
    if not n:
        return "?"
    return f"{n / 1024 ** 2:,.0f} Mo".replace(",", " ")


class Command(BaseCommand):
    help = "Télécharge les fichiers annuels depuis l'API data.gouv.fr puis les importe dans DuckDB."

    def add_arguments(self, parser):
        parser.add_argument("annees", nargs="*", type=int, help="Année(s) à traiter, ex. 2025 2026.")
        parser.add_argument("--liste", action="store_true",
                            help="Affiche les années publiées et leur diagnostic, sans rien télécharger.")
        parser.add_argument("--auto", action="store_true",
                            help="Traite les actions recommandées par le diagnostic (voir --depuis).")
        parser.add_argument("--depuis", type=int,
                            help="Avec --auto : ignore les années antérieures.")
        parser.add_argument("--forcer", action="store_true",
                            help="Retélécharge même si l'année est déjà à jour.")
        parser.add_argument("--sans-import", action="store_true",
                            help="Télécharge et extrait seulement, sans importer dans DuckDB.")
        parser.add_argument("--import-seul", action="store_true",
                            help="N'effectue aucun téléchargement : importe les fichiers déjà présents.")
        parser.add_argument("--garder-zip", action="store_true",
                            help="Conserve l'archive ZIP dans DATA/FICHIERS après extraction.")
        parser.add_argument("--appliquer-udi-com", action="store_true",
                            help="Obsolète, sans effet : UDI_COM est désormais synchronisée "
                                 "automatiquement après chaque import.")
        parser.add_argument("--plan", help="Usage interne : « 2024:telecharger,2023:importer ».")
        parser.add_argument("--suivi", help="Usage interne : identifiant du suivi d'avancement.")

    def handle(self, *args, **opts):
        # Le bouton « Annuler » envoie SIGINT. Un processus lancé depuis un
        # serveur en arrière-plan hérite souvent d'un SIGINT ignoré : on
        # rétablit le comportement normal (KeyboardInterrupt), et SIGTERM
        # (arrêt du service) est traité de la même façon.
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        self.reporter = jobs.Reporter(opts["suivi"], stdout=self.stdout.write)
        lock_fd = self._lock()
        try:
            self._run(opts)
        except KeyboardInterrupt:
            self.reporter.log("Traitement annulé à la demande.", "warning")
            self.reporter.finish("annule", "Annulé par l'utilisateur.")
            raise CommandError("Annulé.")
        except CommandError as exc:
            self.reporter.finish("echec", str(exc))
            raise
        except Exception as exc:
            logger.exception("import_datagouv")
            self.reporter.finish("echec", f"Erreur inattendue : {exc}")
            raise
        else:
            self.reporter.finish("succes")
        finally:
            datagouv.cleanup_temp_files()
            os.close(lock_fd)

    def _lock(self):
        inherited = os.environ.pop(jobs.LOCK_FD_ENV, None)
        if inherited is not None:
            return int(inherited)  # verrou déjà pris par l'écran du back office
        try:
            return jobs.acquire_lock()
        except jobs.JobBusy as exc:
            raise CommandError(f"{exc} Réessayez plus tard.") from exc

    def _run(self, opts):
        try:
            remote = datagouv.list_remote_years()
        except datagouv.DataGouvError as exc:
            raise CommandError(str(exc)) from exc
        if not remote and not opts["import_seul"]:
            raise CommandError("Aucune archive annuelle trouvée dans le jeu de données.")

        if opts["plan"]:
            try:
                plan = jobs.parse_plan(opts["plan"])
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
        elif opts["liste"] or not (opts["annees"] or opts["auto"]):
            self._print_list(remote)
            if not opts["liste"]:
                self.stdout.write("\nPrécisez une ou plusieurs années, ou --auto.")
            return
        else:
            plan = self._select(remote, opts)

        if not plan:
            self.stdout.write(self.style.SUCCESS("Rien à faire : toutes les années suivies sont à jour."))
            return

        failures = []
        for year, action in plan:
            self.reporter.year_state(year, "en_cours")
            try:
                if action == "telecharger":
                    if year not in remote:
                        raise datagouv.DataGouvError("année non publiée sur data.gouv.fr")
                    self._download(remote[year], opts)
                if action == "importer" or not opts["sans_import"]:
                    self._import(year, opts)
                self.reporter.year_state(year, "succes")
            except (datagouv.DataGouvError, ingestion.IngestionError) as exc:
                logger.error("Année %s : %s", year, exc)
                self.reporter.year_state(year, "echec")
                self.reporter.log(f"✗ {year} : {exc}", "error")
                self.stderr.write(self.style.ERROR(f"  ✗ {year} : {exc}"))
                failures.append(year)
            except KeyboardInterrupt:
                self.reporter.year_state(year, "annule")
                raise

        if failures:
            raise CommandError(f"Échec pour : {', '.join(map(str, failures))}")
        self.stdout.write(self.style.SUCCESS("Terminé."))

    # --- sélection ------------------------------------------------------

    def _print_list(self, remote):
        self.stdout.write(f"Jeu de données {datagouv.dataset_id()} — diagnostic :\n")
        for row in datagouv.diagnose(remote):
            res = row["resource"]
            size = _fmt_size(res.filesize) if res else ""
            action = f"  → {row['action_label']}" if row["recommended"] else ""
            self.stdout.write(f"  {row['year']}  {size:>8}  {row['status']}{action}")
            for problem in row["problems"]:
                self.stdout.write(f"          · {problem}")

    def _select(self, remote, opts):
        action = "importer" if opts["import_seul"] else "telecharger"
        if opts["annees"]:
            unknown = [y for y in opts["annees"] if y not in remote]
            if unknown and action == "telecharger":
                raise CommandError(
                    f"Année(s) non publiée(s) sur data.gouv.fr : {', '.join(map(str, unknown))}. "
                    f"Disponibles : {min(remote)}–{max(remote)}."
                )
            plan = []
            for year in sorted(set(opts["annees"])):
                if (action == "telecharger" and not opts["forcer"]
                        and datagouv.local_status(remote[year]) == "a_jour"
                        and not any(f["problem"] for f in datagouv.check_local_files(year).values())):
                    self.stdout.write(f"  {year} déjà à jour (--forcer pour retélécharger).")
                    continue
                plan.append((year, action))
            return plan

        # --auto : on suit les recommandations du diagnostic.
        plan = []
        for row in sorted(datagouv.diagnose(remote), key=lambda r: r["year"]):
            if opts["depuis"] and row["year"] < opts["depuis"]:
                continue
            if row["recommended"] or (opts["forcer"] and row["resource"]):
                if row["status"] == "Version non vérifiable" and not opts["forcer"]:
                    self.stdout.write(
                        f"  {row['year']} : fichiers déposés à la main, ignorés. Lancez "
                        f"« import_datagouv {row['year']} » pour les remplacer par la version publiée."
                    )
                    continue
                plan.append((row["year"], row["action"] or "telecharger"))
        return plan

    # --- traitement -----------------------------------------------------

    def _download(self, resource, opts):
        year = resource.year
        need = datagouv.needed_space(resource)
        if datagouv.free_space() < need:
            raise datagouv.DataGouvError(
                f"espace disque insuffisant : {_fmt_size(need)} nécessaires, "
                f"{_fmt_size(datagouv.free_space())} libres."
            )
        self.reporter.log(f"{year} : téléchargement de {resource.title} ({_fmt_size(resource.filesize)})")
        start = time.monotonic()
        labels = {"telechargement": "Téléchargement", "extraction": "Vérification et extraction"}
        files = datagouv.fetch_year(
            resource, keep_zip=opts["garder_zip"], progress=self.reporter.progress,
            on_step=lambda s: self.reporter.step(year, s, labels[s]),
        )
        self.reporter.log(
            f"✓ {year} : empreinte {resource.checksum_type or '—'} vérifiée, "
            f"{len(files)} fichiers extraits ({time.monotonic() - start:.0f} s)", "success"
        )

    def _import(self, year, opts):
        broken = [f"{f['name']} ({f['problem']})"
                  for f in datagouv.check_local_files(year).values() if f["problem"]]
        if broken:
            raise ingestion.IngestionError("fichiers locaux inutilisables : " + "; ".join(broken))
        self.reporter.step(year, "import", "Import dans la base")
        self.reporter.log(f"{year} : import dans la base…")
        start = time.monotonic()
        counts = ingestion.import_year(year)
        logger.info("Import data.gouv %s : %s", year, counts)
        self.reporter.log(
            f"✓ {year} : {counts['plv']} prélèvements, {counts['result']} résultats importés "
            f"({time.monotonic() - start:.0f} s)", "success"
        )

        self.reporter.step(year, "udi_com", "Synchronisation communes / réseaux")
        result = ingestion.sync_udi_com(year)
        self.reporter.log(f"✓ {year} : " + ingestion.describe_udi_com_sync(year, result), "success")
