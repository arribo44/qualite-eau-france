# Notes de version

Le projet suit une [gestion sémantique des versions](https://semver.org/lang/fr/) :
`MAJEUR.MINEUR.CORRECTIF`. La version courante est définie dans `config/__init__.py`
et affichée en pied de page du site public.

## [1.2.0] — 2026-12-13

### Ajouts
- Encadré « En bref » sur les pages graphique et recherche par paramètre : ce qu'est le
  paramètre et pourquoi on le surveille pour la santé (~110 fiches détaillées, explication
  par famille pour les autres pesticides, PFAS, HAP et solvants).
- Numéro de version affiché en pied de page, notes de version.

## [1.1.0] — 2026-12-13

### Ajouts
- Recherche par paramètre, avec carte des départements.
- Filtres et indicateurs sur les recherches par commune et par réseau ; retour à la liste
  depuis la fiche prélèvement ; flèche de retour en haut de page.
- Fiche prélèvement : paramètres en dépassement surlignés et placés en tête.
- Graphiques pour tous les paramètres quantitatifs, avec seuils tracés et export CSV.
- Page « Indicateurs » de non-conformité.
- Indicateurs clés sur le tableau de bord du back office.
- Thème « Laboratoire » et pages d'erreur 404, 500 et 503 personnalisées.

### Corrections
- Graphiques : un prélèvement rattaché à plusieurs réseaux n'est plus compté plusieurs fois.
- Conclusion « non-conforme » (avec tiret) affichée à tort en vert.

## [1.0.0] — 2026-12-13

Première version publiée : recherche par commune et par réseau, détail des prélèvements,
graphiques pH / chlore, back office (import, mises à jour data.gouv.fr, consultation, purge).

[1.2.0]: https://github.com/arribo44/qualite-eau-france/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/arribo44/qualite-eau-france/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/arribo44/qualite-eau-france/releases/tag/v1.0.0
