"""Construit static/frontoffice/departements.json : les tracés SVG des
départements, déjà projetés, pour la carte choroplèthe de la recherche par
paramètre.

Source : contours administratifs Etalab (data.gouv.fr, Licence Ouverte 2.0),
version simplifiée à 1 000 m :
  https://etalab-datasets.geo.data.gouv.fr/contours-administratifs/2025/geojson/departements-1000m.geojson

Usage : python scripts/build_carte_departements.py chemin/departements-1000m.geojson

Mise en page (viewBox 1000 × 800) : la métropole à gauche ; à droite, un
encart « Paris et petite couronne » (75, 92, 93, 94, trop petits à l'échelle
nationale) puis un encart par département d'outre-mer. Projection
équirectangulaire corrigée par le cosinus de la latitude centrale de chaque
bloc : suffisant pour une carte de départements.
"""

import json
import math
import sys
from pathlib import Path

SORTIE = Path(__file__).resolve().parent.parent / "static" / "frontoffice" / "departements.json"

LARGEUR, HAUTEUR = 1000, 800
METROPOLE = (10, 10, 770, 780)          # x, y, largeur, hauteur disponibles
COLONNE_X, COLONNE_L = 800, 190          # encarts à droite
PARIS = ("75", "92", "93", "94")
OUTRE_MER = [("971", "Guadeloupe"), ("972", "Martinique"), ("973", "Guyane"),
             ("974", "La Réunion"), ("976", "Mayotte")]
ENCART_H = 118
ENCART_ECART = 8


def code_donnees(code):
    """Code GeoJSON (01, 2A, 971) -> code des données SISE-Eaux (001, 02A, 971)."""
    return code.zfill(3)


def anneaux(geometrie):
    if geometrie["type"] == "Polygon":
        return [geometrie["coordinates"]]
    return geometrie["coordinates"]


def emprise(features):
    lons, lats = [], []
    for f in features:
        for polygone in anneaux(f["geometry"]):
            for anneau in polygone:
                for lon, lat in anneau:
                    lons.append(lon)
                    lats.append(lat)
    return min(lons), min(lats), max(lons), max(lats)


def projection(features, boite, marge=4):
    """Fonction (lon, lat) -> (x, y) qui fait tenir les entités dans la boîte."""
    lon0, lat0, lon1, lat1 = emprise(features)
    k_lat = math.cos(math.radians((lat0 + lat1) / 2))
    x, y, w, h = boite
    w, h = w - 2 * marge, h - 2 * marge
    largeur_geo, hauteur_geo = (lon1 - lon0) * k_lat, lat1 - lat0
    echelle = min(w / largeur_geo, h / hauteur_geo)
    dx = x + marge + (w - largeur_geo * echelle) / 2
    dy = y + marge + (h - hauteur_geo * echelle) / 2
    return lambda lon, lat: (dx + (lon - lon0) * k_lat * echelle, dy + (lat1 - lat) * echelle)


def aire(points):
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]))) / 2


def trace(feature, proj, aire_min=0.6, decimales=0):
    morceaux = []
    for polygone in anneaux(feature["geometry"]):
        for i, anneau in enumerate(polygone):
            points = []
            for lon, lat in anneau:
                p = tuple(round(v, decimales) for v in proj(lon, lat))
                if not points or p != points[-1]:
                    points.append(p)
            # Îlots minuscules invisibles à cette échelle : on les retire
            # (sauf s'il ne reste rien du département).
            if len(points) < 3 or (i == 0 and aire(points) < aire_min and len(polygone) == 1
                                   and len(anneaux(feature["geometry"])) > 1):
                continue
            morceaux.append("M" + "L".join(f"{x:g} {y:g}" for x, y in points) + "Z")
    return "".join(morceaux)


def main(source):
    features = json.loads(Path(source).read_text(encoding="utf-8"))["features"]
    par_code = {f["properties"]["code"]: f for f in features}
    metropole = [f for c, f in par_code.items() if len(c) == 2]
    departements, encarts = [], []

    proj = projection(metropole, METROPOLE)
    for f in metropole:
        departements.append({"code": code_donnees(f["properties"]["code"]),
                             "nom": f["properties"]["nom"], "d": trace(f, proj)})

    y = 10
    paris = [par_code[c] for c in PARIS]
    boite = (COLONNE_X, y, COLONNE_L, ENCART_H + 22)
    proj = projection(paris, boite)
    for f in paris:
        departements.append({"code": code_donnees(f["properties"]["code"]), "nom": f["properties"]["nom"],
                             "d": trace(f, proj, aire_min=0, decimales=1), "encart": True})
    encarts.append({"label": "Paris et petite couronne", "x": boite[0], "y": boite[1],
                    "w": boite[2], "h": boite[3]})
    y += boite[3] + ENCART_ECART

    for code, nom in OUTRE_MER:
        boite = (COLONNE_X, y, COLONNE_L, ENCART_H)
        f = par_code[code]
        departements.append({"code": code, "nom": f["properties"]["nom"] or nom,
                             "d": trace(f, projection([f], boite, marge=14), aire_min=0, decimales=1)})
        encarts.append({"label": nom, "x": boite[0], "y": boite[1], "w": boite[2], "h": boite[3]})
        y += ENCART_H + ENCART_ECART

    SORTIE.parent.mkdir(parents=True, exist_ok=True)
    SORTIE.write_text(json.dumps({
        "source": "Contours administratifs Etalab 2025 (data.gouv.fr), Licence Ouverte 2.0",
        "viewBox": f"0 0 {LARGEUR} {max(HAUTEUR, y + 2)}",
        "departements": departements, "encarts": encarts,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{SORTIE} : {len(departements)} tracés, {SORTIE.stat().st_size // 1024} Ko")


if __name__ == "__main__":
    main(sys.argv[1])
