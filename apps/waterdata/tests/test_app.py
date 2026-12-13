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


class CommuneFilterTests(WaterdataTestCase):
    def get(self, **params):
        return self.client.get(reverse("frontoffice:recherche_commune"), {"q": "79081", **params})

    def refs(self, resp):
        return [r["referenceprel"] for r in resp.context["resultats"]]

    def test_facets_and_default_order(self):
        self.load()
        resp = self.get()
        self.assertEqual([a["annee"] for a in resp.context["facets"]["annees"]], [2024])
        self.assertEqual(self.refs(resp), ["P3", "P2", "P1"])
        self.assertFalse(resp.context["filtres_actifs"])
        self.assertContains(resp, 'id="back-to-top"')

    def test_conformity_filters(self):
        self.load()
        self.assertEqual(self.refs(self.get(conformite="non_conforme")), ["P2"])
        self.assertEqual(self.refs(self.get(conformite="reference")), ["P3"])
        self.assertEqual(self.refs(self.get(conformite="conforme")), ["P3", "P1"])
        resp = self.get(conformite="non_conforme")
        self.assertEqual(resp.context["nb_filtres"], 1)
        self.assertEqual(resp.context["stats"]["nb_prelevements"], 3)  # stats globales inchangées

    def test_badges(self):
        self.load()
        badges = {r["referenceprel"]: r["conformite"][1] for r in self.get().context["resultats"]}
        self.assertEqual(badges, {"P1": "Conforme", "P2": "Non conforme", "P3": "Conforme, réf. dépassée"})

    def test_year_network_and_order(self):
        self.load()
        self.assertEqual(self.refs(self.get(annee="2024", ordre="asc")), ["P1", "P2", "P3"])
        self.assertEqual(self.refs(self.get(reseau="079000001")), ["P3", "P2", "P1"])
        resp = self.get(annee="2023")
        self.assertEqual(resp.context["filtres"]["annee"], None)  # année absente : ignorée

    def test_invalid_values_are_ignored(self):
        self.load()
        resp = self.get(reseau="'; DROP TABLE plv; --", conformite="xx", annee="abc", ordre="zz")
        self.assertFalse(resp.context["filtres_actifs"])
        self.assertEqual(resp.context["ordre"], "desc")
        self.assertEqual(len(resp.context["resultats"]), 3)


class ReseauFilterTests(WaterdataTestCase):
    def get(self, q="UGE", **params):
        return self.client.get(reverse("frontoffice:recherche_reseau"), {"q": q, **params})

    def refs(self, resp):
        return [r["referenceprel"] for r in resp.context["resultats"]]

    def test_stats_and_perimeter(self):
        self.load()
        stats = self.get().context["stats"]
        self.assertEqual(stats["nb_prelevements"], 4)
        self.assertEqual(stats["nb_reseaux"], 2)
        self.assertEqual(stats["nb_communes"], 2)
        self.assertEqual(stats["nb_non_conformes"], 1)

    def test_filters(self):
        self.load()
        self.assertEqual(self.refs(self.get(conformite="non_conforme")), ["P2"])
        self.assertEqual(self.refs(self.get(reseau="002000001")), ["P4"])
        self.assertEqual(self.refs(self.get(ordre="asc")), ["P1", "P2", "P3", "P4"])
        resp = self.get(conformite="conforme")
        self.assertEqual(resp.context["nb_filtres"], 3)
        self.assertEqual(resp.context["stats"]["nb_prelevements"], 4)

    def test_commune_column_and_badges(self):
        self.load()
        resp = self.get()
        self.assertContains(resp, "<th>Commune</th>", html=True)
        self.assertEqual({r["conformite"][1] for r in resp.context["resultats"]},
                         {"Conforme", "Non conforme", "Conforme, réf. dépassée"})

    def test_no_match_and_invalid_filters(self):
        self.load()
        resp = self.get(q="zzzz")
        self.assertContains(resp, "Aucun réseau")
        resp = self.get(reseau="inconnu", cddept="999", annee="1900")
        self.assertFalse(resp.context["filtres_actifs"])
        self.assertEqual(len(resp.context["resultats"]), 4)


class BackLinkTests(WaterdataTestCase):
    def detail(self, retour=None):
        params = {"retour": retour} if retour is not None else {}
        return self.client.get(reverse("frontoffice:prelevement_detail", args=["P2"]), params)

    def test_list_links_carry_the_filtered_list(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:recherche_commune"),
                               {"q": "79081", "conformite": "non_conforme"})
        self.assertContains(resp, 'id="plv-P2-079000001"')
        self.assertContains(resp, "?reseau=079000001&amp;retour=/commune/%3Fq%3D79081%26conformite%3Dnon_conforme")

    def test_detail_returns_to_filtered_list_on_the_row(self):
        self.load()
        resp = self.detail("/commune/?q=79081&conformite=non_conforme")
        retour = resp.context["retour"]
        self.assertEqual(retour["url"], "/commune/?q=79081&conformite=non_conforme#plv-P2-079000001")
        self.assertIn("79081", retour["label"])
        self.assertContains(resp, 'href="/commune/?q=79081&amp;conformite=non_conforme#plv-P2-079000001"')

    def test_detail_without_return_points_to_the_commune(self):
        self.load()
        retour = self.detail().context["retour"]
        self.assertEqual(retour["url"], "/commune/?q=79081")

    def test_external_or_unknown_return_urls_are_refused(self):
        self.load()
        for bad in ("https://evil.example.com/", "//evil.example.com/commune/", "/\\evil.example.com",
                    "javascript:alert(1)", "/backoffice/purge/", "/admin/", "/inexistant/"):
            self.assertEqual(self.detail(bad).context["retour"]["url"], "/commune/?q=79081", bad)

    def test_chart_returns_to_the_detail(self):
        self.load()
        detail_url = "/prelevement/P2/?retour=/commune/%3Fq%3D79081"
        resp = self.client.get(reverse("frontoffice:graphique_parametre", args=["79081", "1302"]),
                               {"retour": detail_url})
        self.assertEqual(resp.context["retour"], {"url": detail_url, "label": "Retour au prélèvement"})


class DetailConclusionTests(WaterdataTestCase):
    def test_non_conforme_with_hyphen_is_shown_as_non_conforme(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:prelevement_detail", args=["P2"]))
        self.assertEqual(resp.context["conformite"], ("danger", "Non conforme"))
        self.assertContains(resp, 'class="conclusion conclusion-danger"')
        self.assertNotContains(resp, '<span class="badge badge-success">Eau')


class DepassementTests(WaterdataTestCase):
    def test_evaluation_des_seuils(self):
        from apps.waterdata.query import evaluer_depassements
        rows = evaluer_depassements([
            {"valtraduite": 62.0, "limitequal": "<=50 mg/L", "refqual": ""},
            {"valtraduite": 9.4, "limitequal": "", "refqual": ">=6,5 et <=9 unité pH"},
            {"valtraduite": 7.2, "limitequal": "", "refqual": ">=6,5 et <=9 unité pH"},
            {"valtraduite": 3.0, "limitequal": "<=0 n/(100mL)", "refqual": "", "qualitparam": "O"},
            {"valtraduite": None, "limitequal": "<=50 mg/L", "refqual": ""},
            {"valtraduite": 0.0, "limitequal": "texte libre", "refqual": ""},
        ])
        self.assertEqual([r["ko"] for r in rows], ["limite", "reference", None, None, None, None])

    def test_parametres_en_depassement_surlignes_en_tete(self):
        with open(self.files / "2024" / "DIS_RESULT_2024.txt", "a", encoding="utf-8") as fh:
            fh.write('"079","P2","PH","1302","PH","pH","pH","N","T","7.2","unitépH","X","",'
                     '">=6,5 et <=9 unité pH","7.2","",""\n')
            fh.write('"079","P2","NO3","1340","NO3","Nitrates","Nitrates","N","L","62","mg/L","X",'
                     '"<=50 mg/L","","62","",""\n')
        self.load()
        resp = self.client.get(reverse("frontoffice:prelevement_detail", args=["P2"]))
        self.assertEqual([r["ko"] for r in resp.context["results"]], ["limite", None])
        self.assertEqual(len(resp.context["ko_limites"]), 1)
        self.assertContains(resp, 'class="ko-limite" id="param-1340"')
        self.assertContains(resp, 'href="#param-1340">Nitrates</a>')
        self.assertContains(resp, "Limite dépassée")

    def test_aucun_surlignage_si_conforme(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:prelevement_detail", args=["P1"]))
        self.assertNotContains(resp, "<ul class=\"ko-resume")
        self.assertNotContains(resp, '<tr class="ko-')


def result_line(ref, cd, sigle, lib, valeur, unite, limite="", reference="", qualit="N", dept="079"):
    return (f'"{dept}","{ref}","{sigle}","{cd}","{sigle}","{lib}","","{qualit}","L","{valeur}",'
            f'"{unite}","X","{limite}","{reference}","{valeur}","",""\n')


class RechercheParametreTests(WaterdataTestCase):
    def setUp(self):
        super().setUp()
        with open(self.files / "2024" / "DIS_RESULT_2024.txt", "a", encoding="utf-8") as fh:
            fh.write(result_line("P1", "1340", "NO3", "Nitrates (en NO3)", "12", "mg/L", "<=50 mg/L"))
            fh.write(result_line("P2", "1340", "NO3", "Nitrates (en NO3)", "62", "mg/L", "<=50 mg/L"))
            fh.write(result_line("P4", "1340", "NO3", "Nitrates (en NO3)", "30", "mg/L", "<=50 mg/L", dept="002"))
            fh.write(result_line("P3", "1302", "PH", "pH", "9.4", "unitépH", reference=">=6,5 et <=9 unité pH"))
            fh.write(result_line("P1", "6374", "NO3_NO2", "Nitrates/50 + Nitrites/3", "0.3", "mg/L", "<=1 mg/L"))
        self.load()
        self.url = reverse("frontoffice:recherche_parametre")

    def test_resolution_par_code_sigle_libelle(self):
        from apps.waterdata import query
        for texte in ("1340", "no3", "Nitrates (en NO3)"):
            self.assertEqual(query.resoudre_parametre(texte)[0]["cdparametre"], "1340", texte)
        parametre, candidats = query.resoudre_parametre("nitrate")
        self.assertIsNone(parametre)
        self.assertEqual([p["cdparametre"] for p in candidats], ["1340", "6374"])
        self.assertEqual(query.resoudre_parametre("xyzzy"), (None, []))

    def test_page_indicateurs_et_surlignage(self):
        resp = self.client.get(self.url, {"q": "NO3"})
        self.assertEqual(resp.status_code, 200)
        stats = resp.context["stats"]
        self.assertEqual((stats["nb_analyses"], stats["nb_ko_limite"], stats["nb_communes"],
                          stats["nb_communes_ko"]), (3, 1, 2, 1))
        self.assertEqual(stats["mediane"], 30)
        ko = {r["referenceprel"]: r["ko"] for r in resp.context["resultats"]}
        self.assertEqual(ko, {"P1": None, "P2": "limite", "P4": None})
        self.assertContains(resp, 'class="ko-limite"')
        self.assertEqual(resp.context["historique_entry"]["q"], "1340")

    def test_filtres_depassement_departement_ordre(self):
        resp = self.client.get(self.url, {"q": "1340", "depassement": "limite"})
        self.assertEqual([r["referenceprel"] for r in resp.context["resultats"]], ["P2"])
        self.assertEqual(resp.context["nb_filtres"], 1)
        resp = self.client.get(self.url, {"q": "1340", "cddept": "002"})
        self.assertEqual([r["referenceprel"] for r in resp.context["resultats"]], ["P4"])
        self.assertEqual(resp.context["stats"]["nb_analyses"], 1)
        resp = self.client.get(self.url, {"q": "1340", "ordre": "valeur"})
        self.assertEqual([r["valtraduite"] for r in resp.context["resultats"]], [62, 30, 12])
        # Valeurs inventées ignorées ; filtre « référence » sans objet pour les nitrates.
        resp = self.client.get(self.url, {"q": "1340", "cddept": "999", "annee": "1900",
                                          "depassement": "reference", "ordre": "x"})
        self.assertEqual(resp.context["filtres"], {"annee": None, "cddept": None, "depassement": None})
        self.assertEqual(resp.context["ordre"], "desc")

    def test_reference_de_qualite(self):
        resp = self.client.get(self.url, {"q": "pH", "depassement": "reference"})
        self.assertEqual([(r["referenceprel"], r["ko"]) for r in resp.context["resultats"]],
                         [("P3", "reference")])
        self.assertEqual(resp.context["stats"]["nb_ko_reference"], 1)

    def test_carte_par_departement(self):
        url = reverse("frontoffice:parametre_carte")
        data = self.client.get(url, {"q": "1340"}).json()
        self.assertEqual([m["cle"] for m in data["metriques"]], ["pct_limite", "mediane", "n"])
        self.assertEqual(data["departements"]["079"]["n"], 2)
        self.assertEqual(data["departements"]["079"]["ko_limite"], 1)
        self.assertEqual(data["departements"]["079"]["pct_limite"], 50.0)
        self.assertEqual(data["departements"]["002"]["mediane"], 30)
        # Année inconnue ignorée ; paramètre inconnu : 404.
        self.assertIsNone(self.client.get(url, {"q": "1340", "annee": "1900"}).json()["annee"])
        self.assertEqual(self.client.get(url, {"q": "zzz"}).status_code, 404)
        # pH : référence seulement, pas de limite.
        data = self.client.get(url, {"q": "1302"}).json()
        self.assertEqual([m["cle"] for m in data["metriques"]], ["pct_reference", "mediane", "n"])

    def test_bouton_carte_et_maintien_ouverte(self):
        resp = self.client.get(self.url, {"q": "1340"})
        self.assertContains(resp, 'data-target="#carte-panneau"')
        self.assertNotContains(resp, 'name="carte" value="1"')
        resp = self.client.get(self.url, {"q": "1340", "carte": "1"})
        self.assertContains(resp, 'class="collapse show mb-4" id="carte-panneau"')
        self.assertContains(resp, 'name="carte" value="1"')

    def test_format_des_nombres(self):
        from apps.backoffice.templatetags.backoffice_extras import nombre
        self.assertEqual([nombre(v) for v in (13.1, 14.0, 0.148, 1234.5, 0.00012, 0.0012, None)],
                         ["13,1", "14", "0,148", "1\u202f234,5", "0,00012", "0,0012", ""])

    def test_candidats_et_inconnu(self):
        resp = self.client.get(self.url, {"q": "nitrate"})
        self.assertContains(resp, "Plusieurs paramètres correspondent")
        self.assertContains(resp, "?q=6374")
        resp = self.client.get(self.url, {"q": "xyzzy"})
        self.assertContains(resp, "Aucun paramètre ne correspond")

    def test_autocomplete_et_retour_depuis_le_detail(self):
        data = self.client.get(reverse("frontoffice:parametre_autocomplete"), {"q": "nitr"}).json()
        self.assertEqual([r["cdparametre"] for r in data["results"]], ["1340", "6374"])
        resp = self.client.get(reverse("frontoffice:prelevement_detail", args=["P2"]),
                               {"retour": "/parametre/?q=1340&depassement=limite"})
        self.assertEqual(resp.context["retour"]["label"], "Retour à la liste des analyses « 1340 »")


class GraphiqueTests(WaterdataTestCase):
    def setUp(self):
        super().setUp()
        with open(self.files / "2024" / "DIS_RESULT_2024.txt", "a", encoding="utf-8") as fh:
            fh.write(result_line("P1", "1340", "NO3", "Nitrates (en NO3)", "12.5", "mg/L", "<=50 mg/L"))
            fh.write(result_line("P2", "1340", "NO3", "Nitrates (en NO3)", "62", "mg/L", "<=50 mg/L"))
            fh.write(result_line("P1", "6374", "NO3_NO2", "Nitrates/50 + Nitrites/3", "0.3", "mg/L", "<=1 mg/L"))
            fh.write(result_line("P1", "5901", "ODQ", "Odeur (qualitatif)", "0", "SANS OBJET", qualit="O"))
            fh.write(result_line("P2", "5901", "ODQ", "Odeur (qualitatif)", "0", "SANS OBJET", qualit="O"))
        # P2 rattaché aussi à un second réseau : ne doit pas doubler les points.
        with open(self.files / "2024" / "DIS_PLV_2024.txt", "a", encoding="utf-8") as fh:
            fh.write(plv_line("P2", "2024-02-10", "Eau non-conforme.", "N", "C", reseau="079000099"))
        self.load()
        self.url = reverse("frontoffice:graphique_parametre", args=["79081", "1340"])

    def test_graphique_tout_parametre_quantitatif_avec_seuils(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([r["valtraduite"] for r in resp.context["serie"]], [12.5, 62])
        self.assertEqual(resp.context["nb_ko"], {"limite": 1, "reference": 0})
        self.assertEqual(resp.context["seuils"]["limite"]["max"], 50)
        self.assertEqual([d["ko"] for d in resp.context["chart_data"]], [None, "limite"])
        self.assertContains(resp, "Exporter les mesures (CSV)")

    def test_distribution_sans_doublon_multi_reseau(self):
        from apps.waterdata import query
        commune = query.get_parametre_boxplot("1340", "commune", "79081")
        self.assertEqual([(s["annee"], s["n"]) for s in commune], [(2024, 2)])

    def test_parametres_graphables_et_refus(self):
        resp = self.client.get(reverse("frontoffice:prelevement_detail", args=["P1"]))
        # Nitrates : 2 mesures -> graphique ; 6374 : 1 seule ; odeur : qualitatif.
        self.assertIn("1340", resp.context["chart_codes"])
        self.assertNotIn("6374", resp.context["chart_codes"])
        self.assertNotIn("5901", resp.context["chart_codes"])
        for code in ("5901", "9999"):
            url = reverse("frontoffice:graphique_parametre", args=["79081", code])
            self.assertEqual(self.client.get(url).status_code, 404, code)

    def test_export_csv(self):
        resp = self.client.get(reverse("frontoffice:graphique_parametre_csv", args=["79081", "1340"]))
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn('filename="qualite-eau_79081_1340.csv"', resp["Content-Disposition"])
        texte = resp.content.decode("utf-8")
        self.assertTrue(texte.startswith("\ufeffdate;commune;code_insee"))
        lignes = texte.strip().split("\r\n")
        self.assertEqual(len(lignes), 3)
        self.assertIn(";12,5;mg/L;<=50 mg/L;;", lignes[1])
        self.assertTrue(lignes[2].endswith(";limite de qualité dépassée"))
        resp = self.client.get(reverse("frontoffice:graphique_parametre_csv", args=["79081", "1340"]),
                               {"donnees": "distribution"})
        self.assertEqual(resp.status_code, 200)

    def test_bornes_et_cellules_sures(self):
        from apps.frontoffice.views import _cellule_csv
        from apps.waterdata.query import bornes_seuil
        self.assertEqual(bornes_seuil(">=6,5 et <=9 unité pH"), {"min": 6.5, "max": 9.0})
        self.assertEqual(bornes_seuil("<=50 mg/L"), {"min": None, "max": 50.0})
        self.assertEqual(_cellule_csv("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(_cellule_csv("NIORT"), "NIORT")


class MultiNetworkSampleTests(WaterdataTestCase):
    """Un même prélèvement rattaché à deux réseaux (réseau principal + amont)."""

    def setUp(self):
        super().setUp()
        with open(self.files / "2024" / "DIS_PLV_2024.txt", "a", encoding="utf-8") as fh:
            fh.write(plv_line("P2", "2024-02-10", "Eau non-conforme.", "N", "C", reseau="079000099"))
        self.load()

    def test_rows_have_unique_ids_and_detail_follows_clicked_network(self):
        resp = self.client.get(reverse("frontoffice:recherche_reseau"), {"q": "UGE"})
        self.assertContains(resp, 'id="plv-P2-079000001"')
        self.assertContains(resp, 'id="plv-P2-079000099"')
        url = reverse("frontoffice:prelevement_detail", args=["P2"])
        for reseau in ("079000001", "079000099"):
            resp = self.client.get(url, {"reseau": reseau, "retour": "/reseau/?q=UGE"})
            self.assertEqual(resp.context["plv"]["cdreseau"], reseau)
            self.assertTrue(resp.context["retour"]["url"].endswith(f"#plv-P2-{reseau}"))
            self.assertContains(resp, "Autres réseaux concernés")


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


class DashboardTests(WaterdataTestCase):
    def setUp(self):
        super().setUp()
        self.staff = get_user_model().objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(self.staff)

    def test_empty_database(self):
        resp = self.client.get(reverse("backoffice:dashboard"))
        self.assertContains(resp, "Aucune donnée en base")

    def test_kpis(self):
        self.load()
        resp = self.client.get(reverse("backoffice:dashboard"))
        kpi = resp.context["kpi"]
        self.assertEqual(kpi["nb_prelevements"], 4)
        self.assertEqual(kpi["nb_resultats"], 1)
        self.assertEqual(kpi["nb_communes"], 2)
        self.assertEqual(kpi["nb_reseaux"], 2)
        self.assertEqual(kpi["nb_non_conformes"], 1)
        self.assertEqual(kpi["taux_conformite"], 75.0)
        self.assertEqual(kpi["udi_communes"], 3)
        self.assertEqual(kpi["par_annee"][0]["annee"], 2024)
        self.assertContains(resp, "75,0")

    def test_kpis_refresh_after_purge(self):
        self.load()
        self.client.get(reverse("backoffice:dashboard"))
        purge.purge_year(2024)
        resp = self.client.get(reverse("backoffice:dashboard"))
        self.assertEqual(resp.context["kpi"]["nb_prelevements"], 0)


class IndicateursTests(WaterdataTestCase):
    """Page publique « Indicateurs »."""

    def test_page_sans_donnees(self):
        resp = self.client.get(reverse("frontoffice:indicateurs"))
        self.assertContains(resp, "Aucune donnée")

    def test_chiffres_et_classements(self):
        from unittest import mock
        self.load()
        with mock.patch.dict(query.INDICATEUR_MIN,
                             {"departement": 1, "commune": 1, "distributeur": 1, "reseau": 1}):
            resp = self.client.get(reverse("frontoffice:indicateurs"))
        data = resp.context["data"]
        self.assertEqual(data["prelevements"], 4)
        self.assertEqual(data["non_conformes"], 1)
        self.assertEqual(data["bacterio"], 1)
        self.assertEqual(data["references"], 1)
        self.assertEqual(data["communes_nc"], 1)
        self.assertEqual(data["communes_top"][0]["insee"], "79081")
        self.assertEqual(data["communes_top"][0]["annees"], [2024])
        self.assertEqual(data["departements"][0]["nom"], "Deux-Sèvres")
        self.assertEqual(data["reseaux"][0]["cdreseau"], "079000001")
        self.assertContains(resp, "25,0 %")
        self.assertContains(resp, "conformite=non_conforme")

    def test_nature_et_annee(self):
        self.load()
        resp = self.client.get(reverse("frontoffice:indicateurs"), {"nature": "chimique", "annee": "2024"})
        self.assertEqual(resp.context["data"]["non_conformes"], 0)
        self.assertEqual(resp.context["annee"], 2024)
        # Valeurs inventées ignorées.
        resp = self.client.get(reverse("frontoffice:indicateurs"), {"nature": "x'; drop", "annee": "1900"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["nature"], "")
        self.assertIsNone(resp.context["annee"])

    def test_parametre_en_cause(self):
        from unittest import mock
        (self.files / "2024" / "DIS_RESULT_2024.txt").write_text(
            RESULT.split("\n", 1)[0] + "\n"
            + result_line("P2", "1449", "ECOLI", "Escherichia coli", "3", "n/(100mL)", limite="<=0 n/(100mL)")
            + result_line("P1", "1340", "NO3", "Nitrates", "12", "mg/L", limite="<=50 mg/L"),
            encoding="utf-8")
        self.load()
        data = query.indicateurs()
        self.assertEqual([p["cdparametre"] for p in data["parametres"]], ["1449"])
        self.assertEqual(data["parametres"][0]["part"], 100.0)


class PageIntrouvableTests(WaterdataTestCase):
    def test_404_personnalisee(self):
        resp = self.client.get("/cette-page-n-existe-pas/")
        self.assertEqual(resp.status_code, 404)
        self.assertContains(resp, "Introuvabilium", status_code=404)
        self.assertContains(resp, reverse("frontoffice:recherche_commune"), status_code=404)

    def test_404_echappe_l_adresse(self):
        resp = self.client.get("/<script>alert(1)</script>/")
        self.assertNotContains(resp, "<script>alert(1)", status_code=404)


class PagesErreurTests(WaterdataTestCase):
    def test_500_autonome(self):
        from django.template.loader import render_to_string
        html = render_to_string("500.html")  # sans requête ni contexte, comme Django
        self.assertIn("Fuitium", html)
        self.assertIn("frontoffice/fonts/", html)

    def test_503_base_verrouillee(self):
        from unittest import mock
        from apps.waterdata.duckdb_conn import DatabaseUnavailable
        with mock.patch.object(query, "indicateurs", side_effect=DatabaseUnavailable("verrou")):
            self.load()
            resp = self.client.get(reverse("frontoffice:indicateurs"))
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp["Retry-After"], "120")
        self.assertContains(resp, "Réservoirium", status_code=503)
        self.assertContains(resp, 'http-equiv="refresh"', status_code=503)


class FicheParametreTests(WaterdataTestCase):
    def test_fiches_et_familles(self):
        from apps.waterdata.fiches_parametres import fiche_parametre
        self.assertIn("nourrissons", fiche_parametre("1340")["sante"])
        self.assertFalse(fiche_parametre("1382")["famille"])
        self.assertTrue(fiche_parametre("9999", "ESA truc")["famille"])
        self.assertIn("PFAS", fiche_parametre("9998", "Acide perfluorohexanoïque")["quoi"])
        self.assertIn("Pesticide", fiche_parametre("9997", "Machinazole", "<=0,1 µg/L")["quoi"])
        self.assertIsNone(fiche_parametre("9996", "Inconnu", ""))

    def test_affichee_sur_les_pages(self):
        (self.files / "2024" / "DIS_RESULT_2024.txt").write_text(
            RESULT.split("\n", 1)[0] + "\n"
            + result_line("P1", "1340", "NO3", "Nitrates", "12", "mg/L", limite="<=50 mg/L")
            + result_line("P2", "1340", "NO3", "Nitrates", "60", "mg/L", limite="<=50 mg/L"),
            encoding="utf-8")
        self.load()
        resp = self.client.get(reverse("frontoffice:recherche_parametre"), {"q": "1340"})
        self.assertContains(resp, "Pourquoi le surveiller")
        resp = self.client.get(reverse("frontoffice:graphique_parametre", args=["79081", "1340"]))
        self.assertContains(resp, "nourrissons")


class VersionTests(WaterdataTestCase):
    def test_version_en_pied_de_page(self):
        from config import __version__
        resp = self.client.get(reverse("frontoffice:home"))
        self.assertContains(resp, f"v{__version__}")
