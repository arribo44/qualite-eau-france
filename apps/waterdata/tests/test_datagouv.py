"""Tests hors ligne du téléchargement data.gouv.fr (réseau simulé)."""

import hashlib
import io
import json
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings

from apps.waterdata import datagouv, jobs, purge

from .test_app import PLV_HEADER, RESULT, UDI, plv_line

DATASET_URL = f"{datagouv.API_BASE}/datasets/{datagouv.DEFAULT_DATASET_ID}/"
ZIP_URL = "https://static.data.gouv.fr/resources/x/dis-2024.zip"


def make_zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


GOOD_ZIP = make_zip({
    "DIS_COM_UDI_2024.txt": UDI,
    "DIS_PLV_2024.txt": PLV_HEADER + plv_line("P1", "2024-01-10", "Eau conforme.", "C", "C"),
    "DIS_RESULT_2024.txt": RESULT,
})


def api_payload(zip_bytes, url=ZIP_URL, checksum=None):
    return {"resources": [
        {"id": "r-2024", "title": "dis-2024.zip", "url": url, "filesize": len(zip_bytes),
         "checksum": {"type": "sha1", "value": checksum or hashlib.sha1(zip_bytes).hexdigest()},
         "last_modified": "2026-07-09T14:09:24"},
        {"id": "r-2024-dept", "title": "dis-2024-dept.zip", "url": url, "filesize": 1,
         "checksum": None, "last_modified": "2026-07-10T00:00:00"},
        {"id": "doc", "title": "eau-distrib-documentation.pdf", "url": url, "filesize": 1,
         "checksum": None, "last_modified": "2021-09-03T00:00:00"},
    ]}


class FakeResponse(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self._url = url

    def geturl(self):
        return self._url


def fake_network(routes):
    def urlopen(req, timeout=None):
        url = req.full_url
        if url not in routes:
            raise OSError(f"URL inattendue {url}")
        return FakeResponse(routes[url], url)
    return mock.patch("urllib.request.urlopen", side_effect=urlopen)


class TmpDataMixin:
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.override = override_settings(DATA_FICHIERS_DIR=self.tmp / "FICHIERS",
                                          DUCKDB_PATH=self.tmp / "test.db")
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def zip_file(self, data):
        path = self.tmp / "a.zip"
        path.write_bytes(data)
        return path


class DataGouvUnitTests(TmpDataMixin, SimpleTestCase):
    def test_only_yearly_national_archives_are_listed(self):
        with fake_network({DATASET_URL: json.dumps(api_payload(GOOD_ZIP)).encode()}):
            years = datagouv.list_remote_years()
        self.assertEqual(list(years), [2024])
        self.assertEqual(years[2024].resource_id, "r-2024")

    def test_foreign_host_is_refused(self):
        with self.assertRaises(datagouv.DataGouvError):
            datagouv._check_url("https://evil.example.com/dis-2024.zip")
        with self.assertRaises(datagouv.DataGouvError):
            datagouv._check_url("http://static.data.gouv.fr/dis-2024.zip")

    def test_path_traversal_member_is_refused(self):
        bad = make_zip({"../DIS_PLV_2024.txt": "x", "DIS_RESULT_2024.txt": "x",
                        "DIS_COM_UDI_2024.txt": "x"})
        with self.assertRaises(datagouv.DataGouvError):
            datagouv.extract(2024, self.zip_file(bad))
        self.assertFalse((self.tmp / "DIS_PLV_2024.txt").exists())

    def test_wrong_year_or_incomplete_archive_is_refused(self):
        with self.assertRaises(datagouv.DataGouvError):
            datagouv.extract(2024, self.zip_file(make_zip({"DIS_PLV_2023.txt": "x"})))
        with self.assertRaises(datagouv.DataGouvError):
            datagouv.extract(2024, self.zip_file(make_zip({"DIS_PLV_2024.txt": "x"})))

    def test_checksum_mismatch_leaves_nothing_behind(self):
        payload = api_payload(GOOD_ZIP, checksum="0" * 40)
        with fake_network({DATASET_URL: json.dumps(payload).encode(), ZIP_URL: GOOD_ZIP}):
            res = datagouv.list_remote_years()[2024]
            with self.assertRaises(datagouv.DataGouvError):
                datagouv.fetch_year(res)
        self.assertEqual(list((self.tmp / "FICHIERS").glob("*")), [])


class ImportDataGouvCommandTests(TmpDataMixin, TestCase):
    def run_cmd(self, *args, payload=None):
        out = io.StringIO()
        routes = {DATASET_URL: json.dumps(payload or api_payload(GOOD_ZIP)).encode(), ZIP_URL: GOOD_ZIP}
        with fake_network(routes):
            call_command("import_datagouv", *args, stdout=out, stderr=io.StringIO())
        return out.getvalue()

    def test_full_cycle_then_up_to_date(self):
        out = self.run_cmd("2024")
        self.assertIn("1 prélèvements", out)
        self.assertEqual(purge.list_years_in_db(), [2024])
        state = datagouv.read_local_state(2024)
        self.assertEqual(state["resource_id"], "r-2024")
        # Deuxième passage : rien à retélécharger.
        out = self.run_cmd("--auto")
        self.assertIn("Rien à faire", out)

    def test_unknown_year(self):
        with self.assertRaises(CommandError):
            self.run_cmd("1999")

    def test_valid_untracked_files_are_skipped_by_auto(self):
        year_dir = self.tmp / "FICHIERS" / "2024"
        year_dir.mkdir(parents=True)
        with zipfile.ZipFile(io.BytesIO(GOOD_ZIP)) as zf:
            zf.extractall(year_dir)
        with open(year_dir / "DIS_PLV_2024.txt", "a") as fh:
            fh.write(plv_line("MANUEL", "2024-05-01", "Eau conforme.", "C", "C"))
        out = self.run_cmd("--auto")
        self.assertIn("déposés à la main", out)
        self.assertIn("MANUEL", (year_dir / "DIS_PLV_2024.txt").read_text())

    def test_broken_untracked_files_are_replaced_by_auto(self):
        year_dir = self.tmp / "FICHIERS" / "2024"
        year_dir.mkdir(parents=True)
        (year_dir / "DIS_PLV_2024.txt").write_text("manuel")
        self.run_cmd("--auto")
        self.assertNotEqual((year_dir / "DIS_PLV_2024.txt").read_text(), "manuel")
        self.assertEqual(purge.list_years_in_db(), [2024])

    def test_command_refuses_when_another_job_runs(self):
        fd = jobs.acquire_lock()
        try:
            with self.assertRaises(CommandError):
                self.run_cmd("2024")
        finally:
            import os
            os.close(fd)

    def test_download_only_then_import_only(self):
        self.run_cmd("2024", "--sans-import")
        self.assertEqual(self.diag()["status"], "Téléchargée, non importée")
        self.assertEqual(self.diag()["action"], "importer")
        self.run_cmd("--plan", "2024:importer")
        self.assertEqual(self.diag()["status"], "À jour")
        self.assertEqual(self.diag()["level"], "success")

    # --- diagnostic ---------------------------------------------------

    def diag(self, payload=None):
        payload = payload or api_payload(GOOD_ZIP)
        with fake_network({DATASET_URL: json.dumps(payload).encode()}):
            remote = datagouv.list_remote_years()
        return {r["year"]: r for r in datagouv.diagnose(remote)}[2024]

    def year_file(self, kind):
        return self.tmp / "FICHIERS" / "2024" / f"DIS_{kind}_2024.txt"

    def test_missing_file_is_an_error(self):
        self.run_cmd("2024")
        self.year_file("RESULT").unlink()
        row = self.diag()
        self.assertEqual(row["level"], "danger")
        self.assertEqual(row["action"], "telecharger")
        self.assertTrue(any("DIS_RESULT_2024.txt : manquant" in p for p in row["problems"]))

    def test_truncated_file_is_an_error(self):
        self.run_cmd("2024")
        with open(self.year_file("PLV"), "a") as fh:
            fh.write("ligne en trop\n")
        row = self.diag()
        self.assertEqual(row["status"], "Fichiers erronés ou incomplets")
        self.assertTrue(any("taille différente" in p for p in row["problems"]))

    def test_bad_header_is_an_error(self):
        year_dir = self.tmp / "FICHIERS" / "2024"
        year_dir.mkdir(parents=True)
        for kind in ("COM_UDI", "PLV", "RESULT"):
            self.year_file(kind).write_text("a,b\n1,2\n")
        row = self.diag()
        self.assertEqual(row["level"], "danger")
        self.assertTrue(any("en-tête invalide" in p for p in row["problems"]))
        # L'import local est refusé tant que les fichiers sont erronés.
        with self.assertRaises(CommandError):
            self.run_cmd("--plan", "2024:importer")

    def test_republished_year_needs_update(self):
        self.run_cmd("2024")
        self.assertEqual(self.diag()["status"], "À jour")
        newer = api_payload(GOOD_ZIP, checksum="f" * 40)
        newer["resources"][0]["last_modified"] = "2026-12-01T00:00:00"
        row = self.diag(newer)
        self.assertEqual(row["status"], "Nouvelle version disponible")
        self.assertTrue(row["recommended"])

    def test_interrupted_extraction_is_flagged(self):
        self.run_cmd("2024")
        state = datagouv.read_local_state(2024)
        state["extraction_en_cours"] = True
        datagouv._write_local_state(2024, state)
        self.assertEqual(self.diag()["status"], "Téléchargement interrompu")

    def test_purge_marks_year_as_not_imported(self):
        self.run_cmd("2024")
        purge.purge_year(2024)
        self.assertEqual(self.diag()["status"], "Téléchargée, non importée")


class DataGouvScreenTests(TmpDataMixin, TestCase):
    def setUp(self):
        super().setUp()
        from django.contrib.auth import get_user_model
        from django.core.cache import cache
        cache.clear()
        self.staff = get_user_model().objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(self.staff)
        self.routes = {DATASET_URL: json.dumps(api_payload(GOOD_ZIP)).encode()}

    def test_screen_shows_recommendation(self):
        from django.urls import reverse
        with fake_network(self.routes):
            resp = self.client.get(reverse("backoffice:datagouv"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Lancer les actions recommandées")
        self.assertEqual(resp.context["recommended_plan"], "2024:telecharger")

    def test_api_down_is_explained(self):
        from django.urls import reverse
        with fake_network({}):
            resp = self.client.get(reverse("backoffice:datagouv"))
        self.assertContains(resp, "data.gouv.fr est injoignable")

    def test_start_spawns_background_job_once(self):
        from django.urls import reverse
        with fake_network(self.routes), mock.patch("subprocess.Popen") as popen:
            popen.return_value.pid = 4242
            resp = self.client.post(reverse("backoffice:datagouv_start"), {"plan": "2024:telecharger"})
        self.assertEqual(resp.status_code, 302)
        cmd = popen.call_args.args[0]
        self.assertIn("--plan", cmd)
        self.assertIn("2024:telecharger", cmd)
        status = json.loads(jobs.status_path().read_text())
        self.assertEqual(status["status"], "en_cours")
        self.assertEqual(status["pid"], 4242)

    def test_start_rejects_forged_plan(self):
        from django.urls import reverse
        with fake_network(self.routes), mock.patch("subprocess.Popen") as popen:
            self.client.post(reverse("backoffice:datagouv_start"), {"plan": "1999:telecharger"})
            self.client.post(reverse("backoffice:datagouv_start"), {"plan": "2024:importer"})
            self.client.post(reverse("backoffice:datagouv_start"), {"plan": "2024:rm -rf"})
        popen.assert_not_called()

    def test_start_refused_while_running(self):
        from django.urls import reverse
        fd = jobs.acquire_lock()
        try:
            with fake_network(self.routes), mock.patch("subprocess.Popen") as popen:
                self.client.post(reverse("backoffice:datagouv_start"), {"plan": "2024:telecharger"})
            popen.assert_not_called()
        finally:
            import os
            os.close(fd)

    def test_status_endpoint_requires_staff(self):
        from django.urls import reverse
        self.client.logout()
        resp = self.client.get(reverse("backoffice:datagouv_status"))
        self.assertEqual(resp.status_code, 302)


class UdiComSyncTests(TmpDataMixin, TestCase):
    """Règle UDI_COM : l'année la plus récente fait référence, une année
    plus ancienne ne fait qu'ajouter des lignes absentes."""

    HEADER = "inseecommune,nomcommune,quartier,cdreseau,nomreseau,debutalim\n"

    def write_udi(self, year, rows):
        d = self.tmp / "FICHIERS" / str(year)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"DIS_COM_UDI_{year}.txt").write_text(self.HEADER + "".join(
            f'"{a}","{b}","-","{c}","{n}","{dt}"\n' for a, b, c, n, dt in rows))

    def db_rows(self):
        from apps.waterdata.duckdb_conn import get_connection
        with get_connection() as con:
            return sorted(con.execute(
                "SELECT inseecommune, nomreseau FROM udi_com").fetchall())

    def test_older_year_never_overwrites_newer_data(self):
        from apps.waterdata import ingestion
        self.write_udi(2025, [("79081", "CHAURAY", "R1", "RESEAU NOUVEAU NOM", "2024-01-01")])
        self.write_udi(2022, [("79081", "CHAURAY", "R1", "RESEAU ANCIEN NOM", "2010-01-01"),
                              ("79999", "ANCIENNE COMMUNE", "R2", "RESEAU DISPARU", "2000-01-01")])
        res = ingestion.sync_udi_com(2025)
        self.assertTrue(res["reference"])
        res = ingestion.sync_udi_com(2022)
        self.assertFalse(res["reference"])
        self.assertEqual((res["ajouts"], res["mises_a_jour"], res["ignores"]), (1, 0, 1))
        # Nom récent conservé, commune disparue ajoutée pour l'historique.
        self.assertEqual(self.db_rows(), [("79081", "RESEAU NOUVEAU NOM"), ("79999", "RESEAU DISPARU")])
        self.assertEqual(ingestion.get_udi_com_reference_year(), 2025)

    def test_newer_year_updates_and_becomes_reference(self):
        from apps.waterdata import ingestion
        self.write_udi(2022, [("79081", "CHAURAY", "R1", "ANCIEN", "2010-01-01")])
        self.write_udi(2025, [("79081", "CHAURAY", "R1", "NOUVEAU", "2024-01-01")])
        ingestion.sync_udi_com(2022)
        res = ingestion.sync_udi_com(2025)
        self.assertEqual(res["mises_a_jour"], 1)
        self.assertEqual(self.db_rows(), [("79081", "NOUVEAU")])
        self.assertEqual(ingestion.get_udi_com_reference_year(), 2025)

    def test_manual_apply_of_older_modification_is_refused(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        from apps.waterdata import ingestion
        self.write_udi(2025, [("79081", "CHAURAY", "R1", "NOUVEAU", "2024-01-01")])
        self.write_udi(2022, [("79081", "CHAURAY", "R1", "ANCIEN", "2010-01-01")])
        ingestion.sync_udi_com(2025)
        staff = get_user_model().objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        self.client.post(reverse("backoffice:import_udi_com_apply", args=[2022]),
                         {"inseecommune": "79081", "quartier": "-", "cdreseau": "R1"})
        self.assertEqual(self.db_rows(), [("79081", "NOUVEAU")])


class JobAcknowledgeTests(TmpDataMixin, TestCase):
    def test_finished_job_can_be_dismissed(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        jobs._write_status({"id": "abc", "status": "succes", "plan": [], "log": [], "user": "x",
                            "started_at": 0, "finished_at": 1})
        staff = get_user_model().objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        url = reverse("backoffice:datagouv_acknowledge")
        resp = self.client.post(url, {"job_id": "wrong"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertFalse(resp.json()["ok"])
        resp = self.client.post(url, {"job_id": "abc"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertTrue(resp.json()["ok"])
        self.assertEqual(jobs.read_status()["acquitte_par"], "s")

    def test_running_job_cannot_be_dismissed(self):
        jobs._write_status({"id": "abc", "status": "en_cours", "plan": [], "log": []})
        fd = jobs.acquire_lock()
        try:
            self.assertFalse(jobs.acknowledge("abc", "s"))
        finally:
            import os
            os.close(fd)
