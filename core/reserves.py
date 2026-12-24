# -*- coding: utf-8 -*-
"""Reserves a lire avec le bassin : ce qui manque, et ce qui est douteux.

Le journal du panneau les annoncait, mais lui seul : le PDF et le classeur,
qui sont ce qu'on transmet, sortaient sans un mot d'un bassin coupe a la
frontiere ou d'un service en panne. Ce module dit la meme chose aux deux
livrables.

Un champ que le service n'a pas renseigne reste vide dans la table - jamais
zero - et porte "non interrogé" dans le rapport.
"""

from . import datasets as catalogue

NON_INTERROGE = "non interrogé"

# Champs de la table alimentes par chaque donnee, d'apres le debut de leur
# cle de lecture (cinquieme element de results.BASIN_FIELDS). Les zonages s'en
# deduisent : "zonages." suivi de la cle.
_PREFIXES = {
    "corine": ("ocs.classe_", "ocs.artificialise_", "ocs.agricole_",
               "ocs.foret_", "ocs.humide_", "ocs.eau_"),
    "bati": ("ocs.batiment_", "ocs.zone_habitation_"),
    "foret": ("foret.",),
    "carhab": ("carhab.",),
    "rpg": ("agri.surface_", "agri.part_", "agri.nb_", "agri.taille_",
            "agri.herbe_", "agri.cultures_", "agri.arable_",
            "agri.permanente_", "agri.prairie_", "agri.dominante"),
    "bio": ("agri.bio_",),
    "prairies": ("agri.prairies_",),
    "aoc": ("agri.aoc_",),
    "basias": ("pressions.basias_",),
    "basol": ("pressions.basol_",),
    "sis": ("pressions.sis_",),
    "irep": ("pressions.irep_",),
}


def _prefixes(key):
    if key in catalogue.ZONAGE_KEYS:
        return ("zonages.{0}_".format(key),)
    return _PREFIXES.get(key, (key + ".",))


def non_interroges(result, asked):
    """Donnees demandees que leur service n'a pas rendues.

    asked est l'ensemble des cles demandees. Les masses d'eau et
    l'hydroecoregion n'y figurent que si l'appel a echoue, ce que le pipeline
    note lui-meme dans "pannes" : un point sans masse d'eau est une reponse,
    pas une panne.
    """
    def part(*path):
        value = result
        for name in path:
            value = (value or {}).get(name)
        return value

    places = {
        "corine": ("land_cover", "corine"), "bati": ("land_cover", "bati"),
        "foret": ("land_cover", "foret"), "carhab": ("land_cover", "carhab"),
        "gbif": ("biodiversite",), "roe": ("structures", "roe"),
        "hydrometrie": ("structures", "hydrometrie"),
        "sage": ("gestion_eau", "sage"),
        "vigicrues": ("gestion_eau", "vigicrues"),
        "steu": ("steu",), "population": ("population",),
        "prelevements": ("prelevements",),
    }
    for key in ("rpg", "bio", "prairies", "aoc", "haies", "onf"):
        places[key] = ("agriculture", key)
    for key in catalogue.PRESSION_KEYS:
        places[key] = ("pressions", key)

    missing = set(result.get("pannes") or ())
    missing.update(key for key, path in places.items()
                   if key in asked and part(*path) is None)
    protected = result.get("protected")
    zonages = [key for key in catalogue.ZONAGE_KEYS if key in asked]
    if protected is None:
        missing.update(zonages)
    else:
        missing.update(protected.get("non_interroges") or ())
    return tuple(key for key in catalogue.KEYS if key in missing)


def completer(values, missing, names):
    """Copie des valeurs ou les champs sans reponse disent pourquoi.

    names est la liste des champs affiches, dans leur ordre. Seul le premier
    de chaque donnee recoit la mention : quatre lignes "non interrogé" a la
    suite pour les seuls obstacles n'apprendraient rien de plus.
    """
    from .results import BASIN_FIELDS

    values = dict(values)
    if not missing:
        return values
    keys = {entry[0]: entry[4] or "" for entry in BASIN_FIELDS}
    groups = [_prefixes(key) for key in missing]
    if all(key in missing for key in catalogue.ZONAGE_KEYS):
        groups.append(("zonages.total_", "zonages.nb_sites"))
    for prefixes in groups:
        for name in names:
            if keys.get(name, "").startswith(prefixes) \
                    and values.get(name) in (None, ""):
                values[name] = NON_INTERROGE
                break
    return values


def textes(result):
    """Reserves du bassin, une phrase chacune, la plus lourde en premier."""
    from ..i18n import tr

    lines = list(result.get("reserves") or ())
    missing = result.get("non_interroges") or ()
    if missing:
        lines.append(
            "Service sans réponse au moment du calcul, donnée non interrogée "
            "(et non nulle) : {0}.".format(", ".join(
                tr(catalogue.label_key(key), "fr") for key in missing)))
    protected = result.get("protected") or {}
    for zonage in protected.get("zonages") or ():
        if zonage.get("manquantes"):
            lines.append("{0} : {1} — couche non interrogée.".format(
                zonage["libelle"], ", ".join(zonage["manquantes"])))
    if protected.get("partiel"):
        lines.append("Le total sous zonage environnemental est partiel : il "
                     "lui manque les couches non interrogées.")
    return lines
