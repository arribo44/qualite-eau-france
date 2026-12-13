"""Explications courtes des paramètres analysés : ce que c'est, et pourquoi on
le surveille dans l'eau du robinet.

Textes volontairement simples, à titre informatif. Une fiche précise existe
pour les paramètres les plus analysés ; les autres reçoivent, quand c'est
possible, l'explication de leur famille (pesticides, PFAS, HAP…).
"""

import re

# Textes réutilisés par plusieurs fiches
_PESTICIDE = ("Les limites (0,1 µg/L par substance, 0,5 µg/L au total) sont des seuils de précaution, "
              "fixés bien en dessous des niveaux jugés toxiques : un dépassement signale surtout une "
              "pollution de la ressource en eau, à corriger.")
_METABOLITE = ("Selon leur toxicité, ces produits de dégradation sont soumis à la même limite que les "
               "pesticides ou font l'objet d'une simple surveillance. Ils témoignent de l'usage passé "
               "ou présent du pesticide dans le bassin d'alimentation.")
_THM = ("Formés quand le chlore réagit avec la matière organique de l'eau. Suspectés d'effets "
        "cancérogènes à long terme : on les limite sans jamais sacrifier la désinfection, qui reste prioritaire.")
_HAP = ("Cancérogènes : leurs limites sont très basses. Ils proviennent surtout de revêtements anciens "
        "de canalisations (goudron) ou de pollutions liées aux combustions.")
_PFAS = ("Très persistants, ils s'accumulent dans l'organisme ; ils sont associés à des effets sur le "
         "foie, l'immunité, le cholestérol et à certains cancers.")
_BACT_BANALES = ("Pas un risque en soi : une hausse inhabituelle signale une dégradation du réseau ou "
                 "du traitement.")
_SENSORIEL = ("L'eau doit être agréable à boire : un changement signale souvent un problème dans le "
              "réseau ou le traitement.")
_DUR = "Minéral naturel qui fait la dureté de l'eau."
_MINERAL = ("Sert à évaluer si l'eau est entartrante ou agressive pour les canalisations ; aucun "
            "enjeu sanitaire direct.")

FICHES = {
    # --- Paramètres physico-chimiques de base --------------------------------
    "1302": ("Acidité ou basicité de l'eau (7 = neutre).",
             "Pas de risque direct : une eau trop acide attaque les canalisations et peut libérer du plomb "
             "ou du cuivre ; trop basique, elle entartre et rend la désinfection moins efficace."),
    "1303": ("Quantité de sels minéraux dissous dans l'eau.",
             "Indicateur de minéralisation : un changement brutal peut signaler une pollution ou un "
             "mélange d'eaux d'origines différentes."),
    "1301": ("Température de l'eau au moment du prélèvement.",
             "Une eau tiède (au-delà de 25 °C) favorise la prolifération des bactéries et altère le goût."),
    "1409": ("Température de l'air au moment du prélèvement.",
             "Donnée de contexte : elle aide à interpréter la température de l'eau et les résultats "
             "bactériologiques."),
    "6484": ("Température à laquelle le pH a été mesuré.",
             "Donnée technique, nécessaire pour interpréter correctement le pH."),
    "6488": ("pH auquel l'eau serait en équilibre avec le calcaire.",
             "Comparé au pH mesuré, il indique si l'eau est entartrante ou agressive pour les canalisations."),
    "5907": ("Tendance de l'eau à déposer du calcaire ou à attaquer les canalisations.",
             "Une eau agressive dissout les métaux des tuyaux (plomb, cuivre) ; une eau incrustante entartre."),
    "1295": ("Trouble de l'eau, dû à des particules en suspension.",
             "Les particules peuvent abriter des microbes et les protéger du désinfectant : une eau trouble "
             "est un signal d'alerte sur la ressource ou le traitement."),
    "1309": ("Couleur de l'eau, mesurée en laboratoire.",
             "Surtout un critère de confort ; une coloration peut révéler de la matière organique, du fer "
             "ou du manganèse."),
    "5901": ("Contrôle de l'odeur de l'eau.", _SENSORIEL),
    "5902": ("Contrôle du goût de l'eau.", _SENSORIEL),
    "5900": ("Contrôle visuel de la couleur de l'eau.", _SENSORIEL),
    "6489": ("Contrôle visuel de l'aspect de l'eau (limpide, trouble…).", _SENSORIEL),
    "1841": ("Quantité de matière organique dans l'eau.",
             "Elle nourrit les bactéries du réseau et produit des sous-produits avec le chlore : indicateur "
             "de la qualité de la ressource et de l'efficacité du traitement."),

    # --- Désinfection et sous-produits -------------------------------------
    "1398": ("Désinfectant ajouté pour que l'eau reste saine jusqu'au robinet.",
             "Sa présence protège contre les microbes dans le réseau ; aux doses utilisées, il peut donner "
             "un goût de chlore, sans danger."),
    "1399": ("Chlore libre + chlore combiné (chloramines).",
             "Contrôle de la désinfection ; un écart avec le chlore libre révèle des chloramines, "
             "responsables du goût de « piscine »."),
    "1755": ("Chlore lié à des composés azotés (chloramines).",
             "Moins efficace que le chlore libre, il donne le goût de « piscine » : son suivi aide à "
             "régler la désinfection."),
    "1754": ("Désinfectant utilisé dans certaines usines de traitement.",
             "Suivi pour maîtriser la désinfection et limiter ses sous-produits (chlorites, chlorates)."),
    "1735": ("Sous-produit de la désinfection au dioxyde de chlore.",
             "À fortes doses, il peut abîmer les globules rouges : sa teneur est donc plafonnée."),
    "1752": ("Sous-produit de la désinfection (eau de Javel, dioxyde de chlore).",
             "À fortes doses, il peut gêner le fonctionnement de la thyroïde et abîmer les globules rouges."),
    "1751": ("Sous-produit de l'ozonation d'eaux naturellement riches en bromure.",
             "Cancérogène possible : limite fixée à 10 µg/L."),
    "1135": ("Chloroforme, un trihalométhane (THM).", _THM),
    "1122": ("Bromoforme, un trihalométhane (THM).", _THM),
    "1167": ("Dichloromonobromométhane, un trihalométhane (THM).", _THM),
    "1158": ("Chlorodibromométhane, un trihalométhane (THM).", _THM),
    "2036": ("Somme des quatre trihalométhanes (THM).", _THM),

    # --- Microbiologie -----------------------------------------------------
    "1449": ("Bactérie d'origine intestinale (humaine ou animale).",
             "Sa présence signale une contamination fécale récente, avec un risque de gastro-entérite : "
             "aucune n'est tolérée dans l'eau du robinet."),
    "6455": ("Bactéries d'origine fécale, plus résistantes que E. coli.",
             "Témoins d'une contamination fécale, même ancienne, avec un risque de troubles digestifs : "
             "aucun n'est toléré."),
    "1447": ("Grande famille de bactéries, pas toutes d'origine fécale.",
             "Indicateur de l'efficacité du traitement et de la propreté du réseau : leur présence "
             "appelle une vérification."),
    "5441": ("Bactéries banales de l'eau, cultivées à 36 °C.", _BACT_BANALES),
    "5440": ("Bactéries banales de l'eau, cultivées à 22 °C.", _BACT_BANALES),
    "1042": ("Bactéries très résistantes, présentes sous forme de spores.",
             "Témoins d'une contamination ancienne ou d'une filtration insuffisante ; elles signalent "
             "aussi un risque de parasites résistants au chlore."),
    "1047": ("Bactérie qui prolifère dans l'eau tiède (ballons d'eau chaude, douches).",
             "Dangereuse quand on l'inhale en fines gouttelettes : risque de légionellose, une pneumonie grave."),

    # --- Azote -------------------------------------------------------------
    "1340": ("Composés azotés venant surtout des engrais et des effluents d'élevage.",
             "À forte dose, ils peuvent gêner le transport de l'oxygène dans le sang des nourrissons : "
             "d'où la limite de 50 mg/L."),
    "1339": ("Forme intermédiaire de l'azote, plus toxique que les nitrates.",
             "Même effet sur le sang des nourrissons, à des doses bien plus faibles ; leur présence "
             "signale aussi un problème de traitement."),
    "6374": ("Indice combinant nitrates et nitrites.",
             "Vérifie que l'effet cumulé des deux reste sous le seuil sanitaire (indice ≤ 1)."),
    "1335": ("Forme azotée issue de la dégradation de matières organiques.",
             "Peu toxique aux doses rencontrées, mais elle signale une pollution (rejets, engrais) et "
             "consomme le chlore, ce qui gêne la désinfection."),

    # --- Minéralisation ----------------------------------------------------
    "1345": ("Dureté de l'eau : sa teneur en calcium et magnésium.",
             "Pas de risque sanitaire : une eau dure entartre, une eau très douce peut attaquer les "
             "canalisations."),
    "1347": ("Teneur en carbonates et bicarbonates (le « pouvoir tampon » de l'eau).", _MINERAL),
    "1346": ("Alcalinité liée aux carbonates.", _MINERAL),
    "1328": ("Sels de carbonate dissous.", _MINERAL),
    "1327": ("Bicarbonates dissous, principale forme du calcaire dans l'eau.", _MINERAL),
    "1374": ("Calcium. " + _DUR, "Bon pour la santé ; en excès, il entartre les appareils."),
    "1372": ("Magnésium. " + _DUR, "Bon pour la santé ; à forte dose, léger effet laxatif."),
    "1367": ("Potassium, minéral naturel.", "Sans enjeu sanitaire aux doses présentes dans l'eau."),
    "1375": ("Sodium, d'origine naturelle ou venant d'adoucisseurs, de l'eau de mer ou de rejets.",
             "Surtout pris en compte pour les personnes au régime sans sel ; il donne un goût salé."),
    "1338": ("Sels naturellement présents (gypse) ou d'origine industrielle.",
             "À forte dose, effet laxatif et goût amer ; ils rendent aussi l'eau plus corrosive."),
    "1337": ("Sels (comme le sel de table) d'origine naturelle ou humaine.",
             "Ils donnent un goût salé et favorisent la corrosion des canalisations."),
    "7073": ("Fluor, élément d'origine naturelle.",
             "À faible dose, il protège les dents ; en excès prolongé, il tache l'émail (fluorose) et "
             "fragilise les os."),

    # --- Métaux et éléments ------------------------------------------------
    "1382": ("Métal venant surtout des anciennes canalisations en plomb des logements.",
             "Toxique même à faible dose, surtout pour les jeunes enfants et les femmes enceintes "
             "(développement du cerveau)."),
    "1392": ("Métal des canalisations en cuivre.",
             "À forte dose, troubles digestifs ; il peut aussi donner un goût métallique et tacher "
             "les sanitaires."),
    "1386": ("Métal pouvant provenir des robinetteries et éléments chromés.",
             "Allergisant ; toxique à forte dose."),
    "1369": ("Élément d'origine surtout naturelle (roches).",
             "Toxique à long terme : une exposition prolongée est associée à des cancers et à des "
             "atteintes de la peau."),
    "1388": ("Métal issu de rejets industriels ou d'engrais phosphatés.",
             "Il s'accumule dans les reins et les os : toxique à long terme."),
    "1389": ("Métal d'origine naturelle ou industrielle.",
             "Sa forme hexavalente est cancérogène, d'où une surveillance particulière."),
    "1371": ("Forme la plus toxique du chrome, souvent d'origine industrielle.",
             "Cancérogène : limite spécifique de 6 µg/L."),
    "1376": ("Métal pouvant provenir de soudures ou de certains plastiques.",
             "Toxique à long terme à fortes doses."),
    "1385": ("Oligo-élément d'origine naturelle.",
             "Indispensable en petite quantité, toxique en excès (cheveux, ongles, système nerveux)."),
    "1387": ("Métal d'origine industrielle ou naturelle.",
             "Toxique pour les reins et le système nerveux."),
    "1362": ("Élément d'origine naturelle ou venant de détergents.",
             "À forte dose prolongée, effets possibles sur la reproduction."),
    "1393": ("Métal présent dans les sols ou venant des canalisations.",
             "Sans risque sanitaire aux doses courantes ; il donne une couleur rouille, tache le linge "
             "et favorise les dépôts."),
    "1394": ("Métal d'origine naturelle.",
             "Surtout gênant (eau noirâtre, dépôts) ; à doses élevées et prolongées, il peut agir sur "
             "le système nerveux."),
    "1370": ("Métal venant souvent des produits de traitement de l'eau (floculation).",
             "Indicateur du bon fonctionnement de l'usine ; en excès, il trouble l'eau."),
    "1390": ("Composés d'origine industrielle.",
             "Très toxiques à forte dose : leur présence signale une pollution industrielle."),
    "1084": ("Forme la plus toxique des cyanures, d'origine industrielle.",
             "Très toxiques à forte dose : leur présence signale une pollution industrielle."),
    "1361": ("Métal faiblement radioactif d'origine naturelle (granites).",
             "Sa toxicité est surtout chimique, pour les reins."),

    # --- Composés organiques et matériaux ----------------------------------
    "1753": ("Composé pouvant migrer de certaines canalisations anciennes en PVC.",
             "Cancérogène reconnu : sa limite est très basse (0,5 µg/L)."),
    "1457": ("Résidu de certains produits de traitement de l'eau (polymères).",
             "Cancérogène probable et toxique pour le système nerveux : limite très basse, maîtrisée "
             "par la qualité des produits utilisés."),
    "1494": ("Résidu de certaines résines et produits de traitement.",
             "Cancérogène probable : limite très basse."),
    "1114": ("Hydrocarbure des carburants et de l'industrie.",
             "Cancérogène (leucémies) : limite de 1 µg/L ; sa présence signale une pollution."),
    "1272": ("Solvant industriel (dégraissage, pressing).",
             "Toxique pour le foie et le système nerveux, suspecté cancérogène : signe d'une pollution "
             "de la nappe."),
    "2963": ("Somme de deux solvants industriels (dégraissage, pressing).",
             "Toxiques pour le foie et le système nerveux, suspectés cancérogènes : signe d'une pollution "
             "de la nappe."),
    "1115": ("Benzo(a)pyrène, hydrocarbure aromatique polycyclique (HAP).", _HAP),
    "2033": ("Somme de quatre hydrocarbures aromatiques polycycliques (HAP).", _HAP),
    "2034": ("Somme de six hydrocarbures aromatiques polycycliques (HAP).", _HAP),
    "6219": ("Composé issu d'activités militaires ou industrielles (explosifs, anciens engrais).",
             "Il peut gêner le fonctionnement de la thyroïde, surtout chez le nourrisson et la femme enceinte."),

    # --- PFAS --------------------------------------------------------------
    "8847": ("Somme de 20 PFAS, les « polluants éternels » : composés fluorés très persistants "
             "(antiadhésifs, mousses anti-incendie, textiles…).", _PFAS),
    "6561": ("PFOS, un PFAS (« polluant éternel ») autrefois utilisé dans les mousses anti-incendie.", _PFAS),
    "5347": ("PFOA, un PFAS (« polluant éternel ») autrefois utilisé pour les revêtements antiadhésifs.", _PFAS),

    # --- Radioactivité -----------------------------------------------------
    "2098": ("Forme radioactive de l'hydrogène, rejetée notamment par les installations nucléaires.",
             "Indicateur de rejets : aux niveaux mesurés en France, la dose reçue reste très faible."),
    "2059": ("Estimation de la radioactivité reçue en buvant cette eau pendant un an.",
             "Référence de 0,1 mSv par an : au-delà, des analyses complémentaires sont menées."),
    "1036": ("Radioactivité naturelle due au potassium 40.",
             "Naturelle et sans enjeu ; elle est déduite pour évaluer les autres éléments radioactifs."),

    # --- Pesticides les plus suivis ----------------------------------------
    "6276": ("Somme des pesticides et de leurs produits de dégradation détectés.", _PESTICIDE),
    "1506": ("Glyphosate, herbicide le plus utilisé.", _PESTICIDE),
    "1907": ("AMPA, produit de dégradation du glyphosate (et de certains détergents).", _PESTICIDE),
    "1107": ("Atrazine, herbicide interdit en France depuis 2003, encore présent dans les nappes.", _PESTICIDE),
    "1108": ("Produit de dégradation de l'atrazine, herbicide interdit depuis 2003.", _PESTICIDE),
    "1109": ("Produit de dégradation de l'atrazine et de la simazine, herbicides interdits.", _PESTICIDE),
    "1830": ("Produit de dégradation de l'atrazine, herbicide interdit depuis 2003.", _PESTICIDE),
    "1263": ("Simazine, herbicide interdit, encore présent dans certaines nappes.", _PESTICIDE),
    "6378": ("Produit de dégradation de la chloridazone, herbicide de la betterave interdit depuis 2020.", _METABOLITE),
    "6379": ("Produit de dégradation de la chloridazone, herbicide de la betterave interdit depuis 2020.", _METABOLITE),
    "1133": ("Chloridazone, herbicide de la betterave interdit depuis 2020.", _PESTICIDE),
    "1473": ("Chlorothalonil, fongicide interdit depuis 2020.", _PESTICIDE),
    "8865": ("Produit de dégradation du chlorothalonil, fongicide interdit depuis 2020, très présent "
             "dans les nappes.", _METABOLITE),
    "7717": ("Produit de dégradation du chlorothalonil, fongicide interdit depuis 2020.", _METABOLITE),
    "1221": ("Métolachlore, herbicide du maïs.", _PESTICIDE),
    "6854": ("Produit de dégradation du métolachlore, herbicide du maïs.", _METABOLITE),
    "6853": ("Produit de dégradation du métolachlore, herbicide du maïs.", _METABOLITE),
    "7729": ("Produit de dégradation du métolachlore, herbicide du maïs.", _METABOLITE),
    "1670": ("Métazachlore, herbicide du colza.", _PESTICIDE),
    "6895": ("Produit de dégradation du métazachlore, herbicide du colza.", _METABOLITE),
    "6894": ("Produit de dégradation du métazachlore, herbicide du colza.", _METABOLITE),
    "1101": ("Alachlore, herbicide interdit.", _PESTICIDE),
    "6800": ("Produit de dégradation de l'alachlore, herbicide interdit.", _METABOLITE),
    "6855": ("Produit de dégradation de l'alachlore, herbicide interdit.", _METABOLITE),
    "6856": ("Produit de dégradation de l'acétochlore, herbicide interdit.", _METABOLITE),
    "2011": ("Produit de dégradation du dichlobénil, herbicide interdit.", _METABOLITE),
    "1877": ("Imidaclopride, insecticide néonicotinoïde interdit depuis 2018.", _PESTICIDE),
    "6390": ("Thiaméthoxame, insecticide néonicotinoïde interdit depuis 2018.", _PESTICIDE),
    "1208": ("Isoproturon, herbicide des céréales interdit.", _PESTICIDE),
    "1177": ("Diuron, herbicide interdit en agriculture.", _PESTICIDE),
    "1113": ("Bentazone, herbicide.", _PESTICIDE),
    "1796": ("Métaldéhyde, anti-limaces.", _PESTICIDE),
}

# Familles reconnues au libellé, pour les paramètres sans fiche propre.
_FAMILLES = [
    (re.compile(r"perfluoro|\bPFAS\b|\bPF[A-Z]{2,4}\b", re.I),
     "Composé perfluoré (PFAS), un « polluant éternel ».", _PFAS),
    (re.compile(r"\bESA\b|\bOXA\b|\bNOA\b|desph[ée]nyl|d[ée]s[ée]thyl|d[ée]isopropyl|hydroxy|"
                r"\bR\s?\d{6}\b|m[ée]tabolite", re.I),
     "Produit de dégradation d'un pesticide.", _METABOLITE),
    (re.compile(r"benzo\(|fluoranth|pyr[èe]ne|anthrac|polycycl|\bHAP\b", re.I),
     "Hydrocarbure aromatique polycyclique (HAP).", _HAP),
    (re.compile(r"m[ée]thane$|thane-|thyl[èe]ne", re.I),
     "Solvant ou composé organique volatil.",
     "Surveillé car certains de ces composés sont toxiques ou cancérogènes : leur présence "
     "signale une pollution industrielle ou un sous-produit de traitement."),
]
_SEUIL_PESTICIDE = re.compile(r"^<=\s*0[.,]1\s*µg/L$")


def fiche_parametre(cdparametre, libelle="", limitequal=""):
    """{"quoi", "sante", "famille": bool} ou None si rien de fiable à dire."""
    fiche = FICHES.get(str(cdparametre))
    if fiche:
        return {"quoi": fiche[0], "sante": fiche[1], "famille": False}
    for motif, quoi, sante in _FAMILLES:
        if motif.search(libelle or ""):
            return {"quoi": quoi, "sante": sante, "famille": True}
    if _SEUIL_PESTICIDE.match((limitequal or "").strip()):
        return {"quoi": "Pesticide (ou substance surveillée comme telle).", "sante": _PESTICIDE,
                "famille": True}
    return None
