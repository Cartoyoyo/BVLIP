# -*- coding: utf-8 -*-
"""Zonages environnementaux recoupant le bassin versant.

Dix-sept couches nationales, de natures qu'il ne faut pas confondre :

  inventaire     ZNIEFF de type I et II, zones humides d'importance majeure.
                 Elles ne protegent rien - ce sont des inventaires - mais
                 elles signalent ce qu'un amenagement devra justifier
                 d'ignorer.
  protection     Natura 2000 (ZSC au titre des habitats, ZPS au titre des
                 oiseaux), arretes de protection de biotope, reserves
                 naturelles nationales et regionales, sites Ramsar, et le lot
                 des protections plus rares. Celles-la opposent un regime
                 juridique.
  gestion        sites des conservatoires d'espaces naturels, acquis ou
                 conventionnes pour etre geres.
  compensation   emprises des mesures compensatoires des atteintes a la
                 biodiversite, prescrites aux amenageurs.

Les surfaces ne s'additionnent pas. Une ZNIEFF de type I est presque toujours
incluse dans une ZNIEFF de type II, une ZSC et une ZPS se superposent sur les
memes vallees : sommer les dix lignes annoncerait couramment plus de 100 %
d'un bassin. Le total est donc une union geometrique, calculee comme telle, et
c'est la seule valeur du tableau qui puisse se comparer a la surface du bassin.

Toutes servies par la Geoplateforme, en GeoJSON pagine - voir geoservices. Le
catalogue portait a l'origine deux zonages de pression, servis par le Sandre
en WFS 1.1 : la zone vulnerable aux nitrates et la zone sensible a
l'eutrophisation. Les deux ont ete retirees, non pour ce qu'elles disaient
mais pour la fiabilite du service qui les servait - repondant tantot en une
seconde, tantot en plusieurs dizaines, sans rapport avec la requete ni le
filtre d'emprise applique. La lenteur de l'eutrophisation avait d'abord ete
absorbee en la parallelisant avec le reste plutot qu'en la retirant ; la
meme instabilite s'est ensuite revelee sur les nitrates, ce qui a tranche la
question pour les deux : mieux vaut un catalogue plus court et fiable qu'un
zonage de plus dont on ne sait jamais s'il coutera une seconde ou une minute.

Les dix couches restantes sont interrogees en parallele - voir compute() -
plutot qu'une a une : chacune attend son propre aller-retour reseau, sans
dependre des autres.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from qgis.core import QgsGeometry, QgsJsonUtils

from .geoservices import GeoserviceError, wfs_pages

# (cle, couche, libelle, nature, couleur)
#
# L'ordre est celui du rapport : les inventaires d'abord parce qu'ils sont les
# plus etendus, les protections ensuite, les pressions en dernier.
#
# La couleur sert a la couche QGIS et a la carte du rapport, une teinte par
# zonage. Elle suit la nature plutot que le hasard : verts pour les
# inventaires ZNIEFF, bleus et violets pour les protections reglementaires,
# turquoises pour les territoires geres. Un lecteur qui ne connait pas les
# sigles voit deja de quel ordre releve chaque polygone.
#
# Les teintes sont volontairement franches et saturees, choisies pour se
# detacher nettement du fond de plan et rester reperables meme en couche
# translucide ou sur un ecran de terrain en plein soleil.
ZONAGES = (
    ("znieff1", "patrinat_znieff1:znieff1",
     "ZNIEFF de type I", "inventaire", "#39FF14"),
    ("znieff2", "patrinat_znieff2:znieff2",
     "ZNIEFF de type II", "inventaire", "#ADFF2F"),
    ("zsc", "patrinat_sic:sic",
     "Natura 2000 — ZSC, directive Habitats", "protection", "#0066FF"),
    ("zps", "patrinat_zps:zps",
     "Natura 2000 — ZPS, directive Oiseaux", "protection", "#00BFFF"),
    ("apb", "patrinat_apb:apb",
     "Arrêté de protection de biotope", "protection", "#9D00FF"),
    ("rnn", "patrinat_rnn:rnn",
     "Réserve naturelle nationale", "protection", "#7A00CC"),
    ("rnr", "patrinat_rnr:rnr",
     "Réserve naturelle régionale", "protection", "#E000FF"),
    ("pnr", "patrinat_pnr:pnr",
     "Parc naturel régional", "protection", "#00FFB2"),
    ("ramsar", "patrinat_ramsar:ramsar",
     "Site Ramsar", "protection", "#00FFFF"),
    ("zhumide", "TOURBIERES_ZONES-HUMIDES.BCAE:bcae",
     "Zones humides et tourbières BCAE", "protection", "#FF00A6"),
    ("cen", "patrinat_cen:cen",
     "Conservatoire d'espaces naturels", "gestion", "#FF8C00"),
    ("compens", "MESURES_COMPENSATOIRES:emprises_polygones",
     "Mesures compensatoires", "compensation", "#FFD700"),
    # Quatre couches sous une seule case : elles sont rares - aucune sur
    # l'Allier - et quatre cases presque toujours vides allongeraient
    # l'onglet pour rien. Le site garde la mention de sa couche d'origine.
    ("autres", ("patrinat_pn2:pn", "patrinat_rb:rb",
                "patrinat_bios:bios", "patrinat_aphn:aphn"),
     "Autres protections", "protection", "#FF3030"),
    ("zhim", "ZHIM",
     "Zones humides d'importance majeure", "inventaire", "#00A86B"),
)

# Mention ajoutee au nom d'un site du lot "autres protections", pour qu'un
# coeur de parc national ne se confonde pas avec une reserve biologique.
SUBLABELS = {
    "patrinat_pn2:pn": "parc national",
    "patrinat_rb:rb": "réserve biologique",
    "patrinat_bios:bios": "réserve de biosphère",
    "patrinat_aphn:aphn": "arrêté de protection d'habitat naturel",
}

# La couche des parcs nationaux reunit trois zonages que tout oppose : le
# coeur, seul soumis a la reglementation du parc, l'aire d'adhesion, ou les
# communes suivent une charte, et les reserves integrales. Le prefixe du code
# INPN les distingue.
PARC_NATIONAL = "patrinat_pn2:pn"
PARC_ZONES = (
    ("FR33", "cœur de parc national"),
    ("FR34", "aire d'adhésion de parc national"),
    ("FR35", "réserve intégrale de parc national"),
)

# Le nom servi porte deja "[Aire D'Adhésion]", que la mention repeterait.
_PARC_SUFFIXE = re.compile(r"\s*\[aire d.adh[ée]sion\]\s*$", re.IGNORECASE)

# Couches servies ailleurs que par la Geoplateforme : (url, version WFS).
#
# Les zones humides d'importance majeure viennent du reseau partenarial des
# donnees sur les zones humides, un serveur QGIS qui ne parle que le WFS 1.0
# et 1.1 et ne sert pas de GeoJSON. Elles passent donc par le client WFS de
# QGIS, comme le Sandre, et non par geoservices.
OTHER_SERVICES = {
    "ZHIM": ("http://wms.reseau-zones-humides.org/cgi-bin/wmsfma", "1.1.0"),
}

# Attributs portant le nom du site, dans l'ordre de preference. Les couches de
# l'INPN partagent un schema unique (nom_site, id_mnhn, url_fiche) ; la couche
# BCAE a le sien, les mesures compensatoires et les zones humides aussi.
NAME_KEYS = ("nom_site", "type_zone", "projet", "NOM_ZH")
CODE_KEYS = ("id_mnhn", "id_local", "identifiant", "CODE_ZH")
URL_KEYS = ("url_fiche",)

# Fiche des sites Natura 2000 : celle de l'Agence europeenne pour
# l'environnement (BISE) plutot que celle de l'INPN. Le site de l'INPN ne
# sert plus ses fiches de zones depuis l'incident informatique du Museum ;
# la fiche europeenne reprend le formulaire officiel du site et ne depend
# pas du MNHN. Les autres zonages n'ont pas d'equivalent hors de
# l'INPN et gardent son lien.
NATURA2000_KEYS = ("zsc", "zps")
NATURA2000_URL = "https://biodiversity.europa.eu/sites/natura2000/{0}"

# Les geometries retenues sont unies par paquets plutot qu'en une fois. Une
# union de plusieurs milliers de polygones - la couche BCAE en compte beaucoup
# sur un bassin tourbeux - se paie en memoire autant qu'en temps, la ou une
# union progressive ne garde qu'un seul resultat en cours.
UNION_BATCH = 200


class ProtectedAreasError(RuntimeError):
    """Les zonages n'ont pas pu etre etablis."""


def _first(properties, keys):
    for key in keys:
        value = properties.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _union(geometries):
    """Union d'une liste de geometries, par paquets."""
    merged = None
    for start in range(0, len(geometries), UNION_BATCH):
        batch = list(geometries[start:start + UNION_BATCH])
        if merged is not None:
            batch.append(merged)
        merged = QgsGeometry.unaryUnion(batch)
    return merged


def _clip(geometry, basin):
    if geometry is None or geometry.isEmpty():
        return None
    clipped = geometry.intersection(basin)
    if clipped.isEmpty() or clipped.area() <= 0:
        return None
    return clipped


def _sites_other(typename, basin, bbox):
    """Sites d'une couche servie hors Geoplateforme, par le client WFS QGIS.

    L'emprise est declaree dans l'URI : sans restrictToRequestBBOX, QGIS
    telechargerait la couche nationale avant de la filtrer.
    """
    from qgis.core import QgsFeatureRequest, QgsRectangle, QgsVectorLayer

    url, version = OTHER_SERVICES[typename]
    uri = ("restrictToRequestBBOX='1' srsname='EPSG:2154' typename='{0}' "
           "url='{1}' version='{2}'").format(typename, url, version)
    source = QgsVectorLayer(uri, typename, "WFS")
    if not source.isValid():
        raise ProtectedAreasError("service {0} injoignable".format(url))
    request = QgsFeatureRequest().setFilterRect(QgsRectangle(*bbox))
    names = source.fields().names()
    for feature in source.getFeatures(request):
        clipped = _clip(QgsGeometry(feature.geometry()), basin)
        if clipped is not None:
            yield {name: feature[name] for name in names}, clipped


def _sous_type(typename, properties):
    """Mention du site, et son nom debarrasse de ce qu'elle repete."""
    if typename != PARC_NATIONAL:
        return SUBLABELS.get(typename), properties.get("nom_site")
    code = str(properties.get("id_mnhn") or "")
    nom = _PARC_SUFFIXE.sub("", str(properties.get("nom_site") or ""))
    for prefixe, mention in PARC_ZONES:
        if code.startswith(prefixe):
            return mention, nom
    return SUBLABELS[PARC_NATIONAL], nom


def _sites_du_lot(typenames, basin, bbox, manquantes):
    """Sites d'un lot de couches - les "autres protections".

    Chaque couche est lue pour elle-meme : une couche en panne ne doit pas
    emporter celles qui la suivent. Elle est notee dans manquantes ; si
    aucune n'a repondu, c'est le lot entier qui est en echec.
    """
    motif = None
    for each in typenames:
        try:
            lus = list(_sites(each, basin, bbox))
        except (GeoserviceError, RuntimeError) as exc:
            motif = exc
            manquantes.append(SUBLABELS.get(each, each))
            continue
        for properties, clipped in lus:
            properties = dict(properties)
            mention, nom = _sous_type(each, properties)
            properties["_sous_type"] = mention
            properties["nom_site"] = nom
            yield properties, clipped
    if len(manquantes) == len(typenames):
        raise ProtectedAreasError(str(motif))


def _sites(typename, basin, bbox):
    """Sites d'une couche rencontrant le bassin."""
    if typename in OTHER_SERVICES:
        yield from _sites_other(typename, basin, bbox)
        return
    for page in wfs_pages(typename, bbox=bbox, timeout=90):
        for feature in page:
            geometry = QgsGeometry(
                QgsJsonUtils.geometryFromGeoJson(
                    json.dumps(feature["geometry"])
                )
            )
            clipped = _clip(geometry, basin)
            if clipped is not None:
                yield feature.get("properties") or {}, clipped
        del page


def _zonage(entry, basin, total, bbox):
    """Une couche : ses sites, sa surface d'union, sa part du bassin."""
    key, typename, label, nature, color = entry

    sites = []
    geometries = []
    manquantes = []
    source = (_sites_du_lot(typename, basin, bbox, manquantes)
              if isinstance(typename, tuple)
              else _sites(typename, basin, bbox))
    for properties, clipped in source:
        area = clipped.area()
        nom = _first(properties, NAME_KEYS) or label
        if properties.get("_sous_type"):
            nom = "{0} ({1})".format(nom, properties["_sous_type"])
        code = _first(properties, CODE_KEYS)
        url = _first(properties, URL_KEYS)
        if key in NATURA2000_KEYS and code:
            url = NATURA2000_URL.format(code)
        sites.append({
            "nom": nom,
            "code": code,
            "url": url,
            "surface_ha": area / 1e4,
            "part_pct": 100.0 * area / total if total else None,
            # La part decoupee sur le bassin, et non le site entier : c'est
            # elle qu'on cartographie, sans quoi un parc naturel regional
            # deborderait de plusieurs departements autour du bassin.
            "geometrie": clipped,
        })
        geometries.append(clipped)

    if not geometries:
        # Aucun site : la case reste vide plutot que de porter un zero, qui se
        # confondrait avec une couche interrogee sans succes. Le total, lui,
        # vaut bien zero et dit que le calcul a eu lieu.
        return {
            "cle": key, "libelle": label, "nature": nature, "couleur": color,
            "surface_ha": None, "part_pct": None, "nb_sites": 0,
            "sites": [], "geometrie": None, "manquantes": manquantes,
        }

    merged = _union(geometries)
    area = merged.area() if merged is not None else 0.0
    sites.sort(key=lambda site: -site["surface_ha"])
    return {
        "cle": key, "libelle": label, "nature": nature, "couleur": color,
        "surface_ha": area / 1e4,
        "part_pct": 100.0 * area / total if total else None,
        "nb_sites": len(sites),
        "sites": sites,
        "geometrie": merged,
        "manquantes": manquantes,
    }


def _zonage_safe(entry, basin, total, bbox):
    """Une couche, sans lever : (resultat, erreur), l'un des deux valant None.

    Necessaire pour ramasser le resultat d'un futur sans que l'exception
    d'une couche n'echappe au fil qui l'a lancee.
    """
    try:
        return _zonage(entry, basin, total, bbox), None
    except (GeoserviceError, RuntimeError) as exc:
        return None, "{0} : {1}".format(entry[2], exc)


def compute(basin, keys=None, progress=None):
    """Zonages environnementaux du bassin, une requete par couche, de front.

    keys restreint le relevé aux zonages demandes, dans l'ordre de la table ;
    None les prend tous. Chaque couche attend son propre aller-retour
    reseau, et rien ne les rend dependantes l'une de l'autre : dix requetes
    sequentielles font facilement plusieurs secondes, lancees ensemble le
    total se rapproche de la plus lente d'entre elles.

    Une couche indisponible ne fait pas echouer les suivantes : elle est
    signalee dans la liste des erreurs et le rapport reste produit.
    """
    total = basin.area()
    if total <= 0:
        raise ProtectedAreasError("Bassin de surface nulle.")

    box = basin.boundingBox()
    bbox = (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum())
    wanted = None if keys is None else set(keys)
    entries = [e for e in ZONAGES if wanted is None or e[0] in wanted]

    results = {}
    erreurs = []

    if len(entries) == 1:
        result, error = _zonage_safe(entries[0], basin, total, bbox)
        if error:
            erreurs.append(error)
        else:
            results[entries[0][0]] = result
        if progress:
            progress("Zonages : {0}...".format(entries[0][2]))
    elif entries:
        if progress:
            progress("Zonages : {0} couches, en parallèle...".format(
                len(entries)))
        with ThreadPoolExecutor(max_workers=len(entries)) as pool:
            futures = {
                pool.submit(_zonage_safe, entry, basin, total, bbox): entry
                for entry in entries
            }
            for future in as_completed(futures):
                entry = futures[future]
                result, error = future.result()
                if progress:
                    progress("Zonages : {0}...".format(entry[2]))
                if error:
                    erreurs.append(error)
                else:
                    results[entry[0]] = result

    # L'ordre du catalogue est reconstitue apres coup : les reponses du pool
    # arrivent dans l'ordre ou le serveur les rend, pas dans celui de la
    # table, et le rapport doit toujours lire les zonages dans le meme ordre.
    zonages = [results[e[0]] for e in entries if e[0] in results]

    for zonage in zonages:
        if zonage["manquantes"]:
            erreurs.append("{0} : {1} non interrogée(s)".format(
                zonage["libelle"], ", ".join(zonage["manquantes"])))

    # Le total est une union et non une somme : voir l'en-tete du module.
    covered = _union([z["geometrie"] for z in zonages if z["geometrie"]])
    union_area = covered.area() if covered is not None else 0.0

    # Seule l'union par zonage est jetee : elle n'a servi qu'au total. Les
    # geometries des sites, elles, alimentent la couche QGIS des zonages.
    for zonage in zonages:
        del zonage["geometrie"]

    if not zonages:
        # Aucune couche n'a repondu : un total de 0 ha se lirait comme "le
        # bassin n'est sous aucun zonage", ce que personne n'a verifie.
        return {
            "zonages": [], "total_ha": None, "total_pct": None,
            "nb_sites": None, "partiel": False, "erreurs": erreurs,
            "non_interroges": [e[0] for e in entries],
            "source": "INPN / Patrinat (Géoplateforme)",
        }

    return {
        "zonages": zonages,
        # Les zonages qui n'ont pas repondu, et l'etat du total : il lui
        # manque alors leur part, il faut le dire a cote du chiffre.
        "non_interroges": [e[0] for e in entries if e[0] not in results],
        "partiel": bool(erreurs),
        "total_ha": union_area / 1e4,
        # L'union est deja decoupee sur le bassin : elle ne peut pas le
        # deborder, et le plafond ne corrige qu'une derive d'arrondi qui
        # ferait afficher 100,00000000000226 % dans une exportation brute.
        "total_pct": min(100.0, 100.0 * union_area / total),
        "nb_sites": sum(z["nb_sites"] for z in zonages),
        "erreurs": erreurs,
        "source": "INPN / Patrinat (Géoplateforme)",
    }
