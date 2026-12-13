"""Tests sur une base DuckDB et des fichiers source temporaires (jamais sur
DATA/ réel)."""

import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.waterdata import ingestion, purge, query

UDI = """inseecommune,nomcommune,quartier,cdreseau,nomreseau,debutalim
"79081","CHAURAY","-","079000001","RESEAU A","2010-01-01"
"01001","SAINT-PIERRE","-","001000001","RESEAU B","2010-01-01"
"02001","SAINT-PIERRE","-","002000001","RESEAU C","2010-01-01"
"02001","SAINT-PIERRE","-","002000001","RESEAU C","2015-06-01"
"""

PLV_HEADER = ("cddept,cdreseau,inseecommuneprinc,nomcommuneprinc,cdreseauamont,nomreseauamont,"
              "pourcentdebit,referenceprel,dateprel,heureprel,conclusionprel,ugelib,distrlib,moalib,"
              "plvconformitebacterio,plvconformitechimique,plvconformitereferencebact,"
              "plvconformitereferencechim\n")


def plv_line(ref, date, conclusion, bact, chim, refb="C", refc="C",
             insee="79081", nom="CHAURAY", reseau="079000001"):
    return (f'"079","{reseau}","{insee}","{nom}","","","","{ref}","{date}","10h00",'
            f'"{conclusion}","UGE","DISTRIB","MOA","{bact}","{chim}","{refb}","{refc}"\n')


RESULT = ("cddept,referenceprel,cdparametresiseeaux,cdparametre,libmajparametre,libminparametre,"
          "libwebparametre,qualitparam,insituana,rqana,cdunitereferencesiseeaux,cdunitereference,"
          "limitequal,refqual,valtraduite,casparam,referenceanl\n"
          '"079","P1","PH","1302","PH","pH","pH","N","T","7.5","unitépH","X","","","7.5","",""\n')


class WaterdataTestCase(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.files = self.tmp / "FICHIERS"
        year_dir = self.files / "2024"
        year_dir.mkdir(parents=True)
        (year_dir / "DIS_COM_UDI_2024.txt").write_text(UDI, encoding="utf-8")
        (year_dir / "DIS_PLV_2024.txt").write_text(
            PLV_HEADER
            + plv_line("P1", "2024-01-10", "Eau d'alimentation conforme.", "C", "C")
            # Texte « non-conforme » avec tiret : ancien bug (compté OK).
            + plv_line("P2", "2024-02-10", "Eau d'alimentation non-conforme aux exigences de qualité.", "N", "C")
            # Conforme aux limites mais pas aux références : sanitairement OK.
            + plv_line("P3", "2024-03-10", "Eau conforme aux limites et non conforme aux références.", "C", "C", refc="N")
            + plv_line("P4", "2024-04-10", "Eau conforme.", "C", "C",
                       insee="02001", nom="SAINT-PIERRE", reseau="002000001"),
            encoding="utf-8",
        )
        (year_dir / "DIS_RESULT_2024.txt").write_text(RESULT, encoding="utf-8")
        self.override = override_settings(DATA_FICHIERS_DIR=self.files,
                                          DUCKDB_PATH=self.tmp / "test.db")
        self.override.enable()
        cache.clear()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def load(self):
        ingestion.import_year(2024)
        ingestion.apply_all_udi_com(2024)


class IngestionTests(WaterdataTestCase):
    def test_import_and_purge(self):
        counts = ingestion.import_year(2024)
        self.assertEqual(counts, {"plv": 4, "result": 1})
        self.assertEqual(purge.list_years_in_db(), [2024])
        self.assertEqual(purge.purge_year(2024), {"plv": 4, "result": 1})
        self.assertEqual(purge.list_years_in_db(), [])

    def test_failed_import_keeps_existing_data(self):
        ingestion.import_year(2024)
        (self.files / "2024" / "DIS_RESULT_2024.txt").write_text("colonne_inconnue\nx\n")
        with self.assertRaises(ingestion.IngestionError):
            ingestion.import_year(2024)
        # PLV n'a pas été vidée : la transaction a été annulée.
        with ingestion.get_connection() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM plv").fetchone()[0], 4)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM result").fetchone()[0], 1)

    def test_udi_com_duplicate_keys_are_preserved(self):
        self.load()
        with ingestion.get_connection() as con:
            rows = con.execute(
                "SELECT debutalim FROM udi_com WHERE inseecommune = '02001' ORDER BY debutalim"
            ).fetchall()
        self.assertEqual(rows, [("2010-01-01",), ("2015-06-01",)])
        # Ré-appliquer une clé ne doit pas écraser les deux lignes avec les mêmes valeurs.
        ingestion.apply_udi_com_row(2024, "02001", "-", "002000001")
        with ingestion.get_connection() as con:
            rows = con.execute(
                "SELECT debutalim FROM udi_com WHERE inseecommune = '02001' ORDER BY debutalim"
            ).fetchall()
        self.assertEqual(rows, [("2010-01-01",), ("2015-06-01",)])
        self.assertEqual(ingestion.diff_udi_com(2024), [])


class FrontofficeTests(WaterdataTestCase):
    def test_conformity_stats_use_official_codes(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:recherche_commune"), {"q": "chauray"})
        stats = resp.context["stats"]
        self.assertEqual(stats["nb_prelevements"], 3)
        self.assertEqual(stats["nb_ok"], 2)            # P1 + P3
        self.assertEqual(stats["nb_non_conformes"], 1)  # P2 (« non-conforme »)
        self.assertEqual(stats["nb_ref_non_conformes"], 1)

    def test_stats_are_not_truncated_by_list_limit(self):
        self.load()
        stats = query.stats_plv_by_reseaux(["079000001"], insee_codes=["79081"])
        rows = query.search_plv_by_reseaux(["079000001"], insee_codes=["79081"], limit=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["nb_prelevements"], 3)

    def test_homonyms_require_a_choice(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:recherche_commune"), {"q": "Saint-Pierre"})
        self.assertEqual([h["inseecommune"] for h in resp.context["homonymes"]], ["01001", "02001"])
        self.assertIsNone(resp.context["stats"])
        resp = self.client.get(reverse("frontoffice:recherche_commune"), {"q": "02001"})
        self.assertEqual(resp.context["stats"]["nb_prelevements"], 1)

    def test_reseau_search_min_length(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:recherche_reseau"), {"q": "ug"})
        self.assertTrue(resp.context["trop_court"])
        self.assertEqual(resp.context["resultats"], [])
        resp = self.client.get(reverse("frontoffice:recherche_reseau"), {"q": "UGE"})
        self.assertEqual(len(resp.context["resultats"]), 4)


class SearchHelpTests(WaterdataTestCase):
    def test_help_and_examples_are_shown(self):
        for name in ("frontoffice:recherche_commune", "frontoffice:recherche_reseau"):
            resp = self.client.get(reverse(name))
            self.assertContains(resp, "Exemples :")
            self.assertContains(resp, "Recherches récentes")
            self.assertIsNone(resp.context["historique_entry"])

    def test_only_successful_searches_are_remembered(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:recherche_commune"), {"q": "chauray"})
        self.assertEqual(resp.context["historique_entry"], {"q": "79081", "label": "CHAURAY (79081)"})
        for q in ("inconnue", "Saint-Pierre"):  # aucun résultat / homonymes à départager
            resp = self.client.get(reverse("frontoffice:recherche_commune"), {"q": q})
            self.assertIsNone(resp.context["historique_entry"])
        resp = self.client.get(reverse("frontoffice:recherche_reseau"), {"q": "UGE"})
        self.assertEqual(resp.context["historique_entry"], {"q": "UGE", "label": "UGE"})
        resp = self.client.get(reverse("frontoffice:recherche_reseau"), {"q": "zzzz"})
        self.assertIsNone(resp.context["historique_entry"])

    def test_history_label_is_escaped(self):
        resp = self.client.get(reverse("frontoffice:recherche_reseau"), {"q": "</script><b>"})
        self.assertNotContains(resp, "</script><b>")


class BackofficeSecurityTests(WaterdataTestCase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.staff = User.objects.create_user("staff", password="Mot-de-passe-solide-1", is_staff=True)
        self.user = User.objects.create_user("simple", password="Mot-de-passe-solide-2")

    def test_non_staff_cannot_purge(self):
        ingestion.import_year(2024)
        self.client.force_login(self.user)
        resp = self.client.post(reverse("backoffice:purge_run", args=[2024]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("backoffice:login"), resp["Location"])
        self.assertEqual(purge.list_years_in_db(), [2024])

    def test_staff_can_purge(self):
        ingestion.import_year(2024)
        self.client.force_login(self.staff)
        self.client.post(reverse("backoffice:purge_run", args=[2024]))
        self.assertEqual(purge.list_years_in_db(), [])

    def test_login_lockout(self):
        url = reverse("backoffice:login")
        for _ in range(5):
            self.client.post(url, {"username": "staff", "password": "mauvais"})
        # Même le bon mot de passe est refusé pendant le blocage.
        resp = self.client.post(url, {"username": "staff", "password": "Mot-de-passe-solide-1"})
        self.assertEqual(resp.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_successful_login(self):
        resp = self.client.post(reverse("backoffice:login"),
                                {"username": "staff", "password": "Mot-de-passe-solide-1"})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)
