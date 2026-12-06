"""Company directory sync (GPSE: Genie Physique & Systemes Embarques) around Plouedern (<= 45 min IGN)."""
from __future__ import annotations

import logging
import re
import time
import unicodedata
from typing import Any

import httpx

from .geo import ZONES, classify_travel_time, ensure_zones_isochrones, haversine_km

logger = logging.getLogger(__name__)

SIRENE_NEAR_URL = "https://recherche-entreprises.api.gouv.fr/near_point"

TRANCHES_GE_10 = "11,12,21,22,31,32,41,42,51,52,53"
VALID_LOCAL_TRANCHES = {"11", "12", "21", "22", "31", "32", "41", "42", "51", "52", "53"}

EFFECTIF_LABELS: dict[str, str] = {
    "00": "0 salarié",
    "01": "1–2 salariés",
    "02": "3–5 salariés",
    "03": "6–9 salariés",
    "11": "10–19 salariés",
    "12": "20–49 salariés",
    "21": "50–99 salariés",
    "22": "100–199 salariés",
    "31": "200–249 salariés",
    "32": "250–499 salariés",
    "41": "500–999 salariés",
    "42": "1 000–1 999 salariés",
    "51": "2 000–4 999 salariés",
    "52": "5 000–9 999 salariés",
    "53": "10 000+ salariés",
    "NN": "Effectif site N/C",
}

CORE_GPSE_NAF: dict[str, tuple[str, list[str]]] = {
    "26.11Z": ("Fabrication de composants électroniques", ["Électronique", "Composants"]),
    "26.12Z": ("Fabrication de cartes électroniques assemblées", ["Électronique", "Cartes PCB"]),
    "26.20Z": ("Fabrication d'ordinateurs et d'équipements périphériques", ["Hardware", "Embarqué"]),
    "26.30Z": ("Fabrication d'équipements de communication, RF et télécoms", ["RF / Télécoms", "Électronique"]),
    "26.51A": ("Fabrication d'équipements d'aide à la navigation, radar et sonar", ["Radar / Sonar", "Embarqué"]),
    "26.51B": ("Fabrication d'instrumentation scientifique et technique", ["Instrumentation", "Capteurs", "Physique"]),
    "26.60Z": ("Fabrication d'équipements d'irradiation médicale, électromédicale et électrothérapeutique", ["Physique Médicale", "Instrumentation"]),
    "26.70Z": ("Fabrication de matériels optique et photographique", ["Optique", "Photonique"]),
    "27.11Z": ("Fabrication de moteurs, génératrices et transformateurs électriques", ["Électrotechnique", "Énergie"]),
    "27.12Z": ("Fabrication de matériel de distribution et de commande électrique", ["Électrotechnique", "Contrôle-Commande"]),
    "27.90Z": ("Fabrication d'autres matériels électriques et automatismes", ["Électronique", "Industrie"]),
    "30.11Z": ("Construction de navires et structures flottantes (systèmes embarqués navals)", ["Naval", "Embarqué"]),
    "30.30Z": ("Construction aéronautique et spatiale", ["Aéro / Spatial", "Embarqué"]),
    "72.19Z": ("R&D en autres sciences physiques et naturelles", ["R&D", "Physique", "Instrumentation"]),
}

MAJOR_GPSE_NAF: dict[str, tuple[str, list[str]]] = {
    "71.12B": ("Ingénierie et études techniques (systèmes complexes, embarqué, défense, physique)", ["Ingénierie", "Embarqué"]),
    "71.20B": ("Analyses, essais et inspections techniques (CND, métrologie, qualification)", ["Essais / CND", "Métrologie"]),
    "33.15Z": ("Réparation et maintenance navale militaire et systèmes embarqués", ["Naval", "Embarqué"]),
    "33.13Z": ("Réparation de matériels électroniques et optiques", ["Électronique", "Optique"]),
    "62.01Z": ("Développement logiciel temps réel / embarqué / scientifique", ["Logiciel Embarqué", "Temps Réel"]),
    "62.02A": ("Conseil en ingénierie des systèmes critiques et logiciels embarqués", ["Ingénierie", "Embarqué"]),
    "85.42Z": ("Enseignement supérieur et laboratoires de recherche (Physique / Électronique)", ["Recherche", "Physique"]),
}

FLAGSHIP_PROFILES: list[tuple[str, dict[str, Any]]] = [
    ("THALES", {
        "tags": ["Embarqué", "Radar / Sonar", "RF", "Physique", "Défense"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Thales DMS à Brest : leader mondial radar/sonar, guerre électronique, systèmes embarqués critiques, acoustique sous-marine et traitement du signal.",
        "site": "https://www.thalesgroup.com/fr",
        "careers": "https://thales.wd3.myworkdayjobs.com/fr-FR/Careers",
    }),
    ("NAVAL GROUP", {
        "tags": ["Naval", "Embarqué", "Acoustique", "Énergie", "Défense"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Architecte naval à Brest : systèmes embarqués de combat, propulsion/énergie, capteurs, hydrodynamique, automatisme et essais à la mer.",
        "site": "https://www.naval-group.com",
        "careers": "https://www.naval-group.com/fr/nous-rejoindre",
    }),
    ("EXAIL", {
        "tags": ["Robotique", "Optique", "Sonar", "Embarqué", "Navigation"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Haute technologie à Brest et Guipavas (ex-iXblue / ECA Group) : drones sous-marins (AUV/ROV), sonar, centrales inertielles, photonique et électronique embarquée.",
        "site": "https://www.exail.com",
        "careers": "https://www.exail.com/careers",
    }),
    ("IFREMER", {
        "tags": ["Instrumentation", "Océanographie", "Capteurs", "Physique", "Robotique"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Centre Ifremer Bretagne à Plouzané : instrumentation océanographique, capteurs physico-chimiques (optodes), acoustique ADCP, engins sous-marins et physique marine.",
        "site": "https://www.ifremer.fr",
        "careers": "https://www.ifremer.fr/fr/nous-rejoindre",
    }),
    ("ZF AUTOCRUISE", {
        "tags": ["Radar", "RF", "Embarqué", "Électronique", "Automobile"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Site R&D et production à Plouzané (ex-Autocruise / TRW) : radars embarqués 77 GHz ADAS, antennes hyperfréquences, hardware électronique et tests RF.",
        "site": "https://www.zf.com",
        "careers": "https://jobs.zf.com",
    }),
    ("UNSEENLABS", {
        "tags": ["Spatial", "RF", "Nanosatellites", "Traitement du Signal", "Embarqué"],
        "taille": "PME",
        "priorite": 1,
        "desc": "Leader européen de la détection RF spatiale par nanosatellites (implantation à Brest) : physique radiofréquence, antennes, traitement du signal et embarqué.",
        "site": "https://unseenlabs.space",
        "careers": "https://unseenlabs.space/careers/",
    }),
    ("EXXELIA", {
        "tags": ["Composants", "Électronique", "Spatial / Défense", "Matériaux"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Site industriel à Locmaria-Plouzané (ex-Eurofarad / Alcon) : conception de composants électroniques passifs (condensateurs, magnétiques, filtres) pour spatial et défense.",
        "site": "https://www.exxelia.com",
        "careers": "https://www.exxelia.com/en/careers",
    }),
    ("HENSOLDT NEXEYA", {
        "tags": ["Embarqué", "Électronique", "Défense", "Bancs de Test"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Ingénierie électronique critique à Brest : systèmes embarqués défense/aéronautique, conversions d'énergie, calculateurs et bancs de test industriels.",
        "site": "https://www.hensoldt.net",
        "careers": "https://www.hensoldt.net/career",
    }),
    ("SERCEL", {
        "tags": ["Acoustique", "Capteurs", "Instrumentation", "Électronique", "Signal"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Conception d'équipements sismiques, capteurs géophysiques, hydrophones, câbles instrumentés et électronique d'acquisition sous-marine à Brest.",
        "site": "https://www.sercel.com",
        "careers": "https://www.sercel.com/careers",
    }),
    ("CNRS", {
        "tags": ["Recherche", "Physique", "Optique", "Électronique", "Signal"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Unités mixtes à Brest/Plouzané (Lab-STICC en systèmes embarqués/RF/photonique, LOPS en physique océanique, OPTIMAG en optique/magnétisme).",
        "site": "https://www.cnrs.fr",
        "careers": "https://emploi.cnrs.fr",
    }),
    ("ENSTA", {
        "tags": ["Recherche", "Robotique", "Acoustique", "Embarqué", "Hydrodynamique"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Grande école et laboratoires R&D à Brest (IRDL, Lab-STICC) : acoustique sous-marine, robotique autonome, capteurs, matériaux et énergie marine.",
        "site": "https://www.ensta-bretagne.fr",
        "careers": "https://www.ensta-bretagne.fr/fr/recrutement",
    }),
    ("INSTITUT MINES-TELECOM", {
        "tags": ["Recherche", "Photonique", "RF", "Électronique", "Embarqué"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "IMT Atlantique à Plouzané : départements Micro-ondes/RF, Optique/Photonique, Traitement du Signal, Lab-STICC et systèmes embarqués.",
        "site": "https://www.imt-atlantique.fr",
        "careers": "https://www.imt-atlantique.fr/fr/ecole/travailler-imt-atlantique",
    }),
    ("IMT ATLANTIQUE", {
        "tags": ["Recherche", "Photonique", "RF", "Électronique", "Embarqué"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "IMT Atlantique à Plouzané : départements Micro-ondes/RF, Optique/Photonique, Traitement du Signal, Lab-STICC et systèmes embarqués.",
        "site": "https://www.imt-atlantique.fr",
        "careers": "https://www.imt-atlantique.fr/fr/ecole/travailler-imt-atlantique",
    }),
    ("UNIVERSITE DE BREST", {
        "tags": ["Recherche", "Physique", "Optique", "Acoustique", "Matériaux"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "UBO à Brest/Plouzané : laboratoires OPTIMAG (optique, magnétisme), Lab-STICC (électronique/hyperfréquences), CEMCA et IUEM (instrumentation marine).",
        "site": "https://www.univ-brest.fr",
        "careers": "https://www.univ-brest.fr/fr/recrutement",
    }),
    ("FRANCE ENERGIES MARINES", {
        "tags": ["Énergie", "Physique", "Instrumentation", "Modélisation", "Capteurs"],
        "taille": "PME",
        "priorite": 1,
        "desc": "Institut pour la transition énergétique à Plouzané : physique des éoliennes offshore / hydroliennes, capteurs en mer, instrumentation et mécanique des fluides.",
        "site": "https://www.france-energies-marines.org",
        "careers": "https://www.france-energies-marines.org/institut/offres-demploi/",
    }),
    ("INEO DEFENSE", {
        "tags": ["Télécoms", "RF", "Défense", "Électronique", "Antennes"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Equans / Ineo Defense (Saint-Martin-des-Champs / Morlaix) : conception de systèmes de télécommunications militaires, antennes RF, baies et radômes.",
        "site": "https://www.equans.fr",
        "careers": "https://www.equans.fr/carrieres",
    }),
    ("ACTIA AUTOMOTIVE", {
        "tags": ["Électronique", "Embarqué", "Firmware", "Bancs de Test"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Pôle R&D à Brest : électronique embarquée véhicule, architectures multiplexées CAN, diagnostic et calculateurs embarqués.",
        "site": "https://www.actia.com",
        "careers": "https://jobs.actia.com",
    }),
    ("GRASS VALLEY", {
        "tags": ["Électronique", "FPGA", "Signal", "Vidéo / Broadcast", "Embarqué"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Site R&D à Plouzané : ingénierie électronique, FPGA/VHDL, traitement vidéo temps réel et systèmes broadcast.",
        "site": "https://www.grassvalley.com",
        "careers": "https://www.grassvalley.com/company/careers/",
    }),
    ("SHADOW ROBOT", {
        "tags": ["Robotique", "Mécatronique", "Capteurs", "Embarqué"],
        "taille": "PME",
        "priorite": 1,
        "desc": "Antenne française à Brest de The Shadow Robot Company : mains robotiques dextres, capteurs tactiles, contrôle-commande et mécatronique.",
        "site": "https://www.shadowrobot.com",
        "careers": "https://www.shadowrobot.com/careers/",
    }),
    ("CAPGEMINI", {
        "tags": ["Ingénierie", "Embarqué", "Défense", "Modélisation", "Bancs de Test"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Capgemini Engineering (ex-Altran) à Brest : R&D externalisée en systèmes embarqués, logiciels temps réel, calcul physique/CFD et qualification navale/défense.",
        "site": "https://www.capgemini.com/fr-fr/",
        "careers": "https://www.capgemini.com/fr-fr/carrieres/",
    }),
    ("ALTRAN", {
        "tags": ["Ingénierie", "Embarqué", "Défense", "Modélisation"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Capgemini Engineering (Altran) à Brest : R&D systèmes embarqués, électronique, bancs d'essais et physique appliquée pour Naval Group et Thales.",
        "site": "https://www.capgemini.com/fr-fr/",
        "careers": "https://www.capgemini.com/fr-fr/carrieres/",
    }),
    ("JABIL", {
        "tags": ["Électronique", "Cartes PCB", "Industrialisation", "Tests"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Site industriel électronique haute fiabilité à Brest : assemblage cartes électroniques complexes, tests fonctionnels et métrologie industrielle.",
        "site": "https://www.jabil.com",
        "careers": "https://careers.jabil.com",
    }),
    ("PROTECNO", {
        "tags": ["Électronique", "Cartes PCB", "Prototypage", "CMS"],
        "taille": "PME",
        "priorite": 1,
        "desc": "Bureau d'études et fabrication de cartes électroniques à Brest : routage PCB, prototypage rapide et intégration électronique.",
        "site": "https://www.protecno.fr",
        "careers": "https://www.protecno.fr",
    }),
    ("DETI", {
        "tags": ["Électronique", "Cartes PCB", "Embarqué", "Industrie"],
        "taille": "PME",
        "priorite": 1,
        "desc": "Développements Électroniques et Technologies Industrielles à Brest : conception électronique sur mesure, capteurs et systèmes embarqués industriels.",
        "site": "https://www.deti.fr",
        "careers": "https://www.deti.fr",
    }),
    ("OCEAN DATA LAB", {
        "tags": ["Instrumentation", "Physique", "Télédétection", "Satellites"],
        "taille": "PME",
        "priorite": 1,
        "desc": "PME scientifique à Locmaria-Plouzané : physique océanographique satellitaire, traitement du signal SAR/optique et calibration de mesures.",
        "site": "https://oceandatalab.com",
        "careers": "https://oceandatalab.com",
    }),
    ("ROBOPL", {
        "tags": ["Robotique", "Capteurs", "CND", "Embarqué"],
        "taille": "PME",
        "priorite": 1,
        "desc": "PME robotique à Brest : robots d'inspection industrielle et sous-marine, contrôle non destructif (ultrasons/capteurs) et mécatronique.",
        "site": "https://www.roboplanet.fr",
        "careers": "https://www.roboplanet.fr",
    }),
    ("CS GROUP", {
        "tags": ["Embarqué", "Défense", "Temps Réel", "Systèmes Critiques"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "CS Group (Sopra Steria) à Plouzané : conception de systèmes critiques embarqués, fusion de données capteurs, radar et systèmes de combat.",
        "site": "https://www.csgroup.eu",
        "careers": "https://www.csgroup.eu/fr/carrieres/",
    }),
    ("AKKODIS", {
        "tags": ["Ingénierie", "Embarqué", "Électronique", "Simulation"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Akkodis (ex-Akka/Modis) à Brest : ingénierie électronique, embarqué C/VHDL, mécatronique et essais pour défense et énergie.",
        "site": "https://www.akkodis.com/fr",
        "careers": "https://www.akkodis.com/fr/carrieres",
    }),
    ("SEGULA", {
        "tags": ["Ingénierie", "Embarqué", "Naval", "Énergie", "Calcul"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Segula Technologies à Brest : bureaux d'études en ingénierie navale, énergie, automatisme, électronique et simulation numérique.",
        "site": "https://www.segulatechnologies.com/fr/",
        "careers": "https://careers.segulatechnologies.com/fr/",
    }),
    ("ALTEN", {
        "tags": ["Ingénierie", "Embarqué", "Systèmes", "Défense"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Conseil en ingénierie à Brest : systèmes embarqués, logiciels critiques C/C++, essais et validation matériel.",
        "site": "https://www.alten.fr",
        "careers": "https://www.alten.fr/carriere/",
    }),
    ("SII", {
        "tags": ["Ingénierie", "Embarqué", "Défense", "Signal"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "SII à Brest : projets défense et naval en systèmes embarqués, traitement du signal sonar/radar et logiciels temps réel.",
        "site": "https://sii-group.com/fr-FR",
        "careers": "https://sii-group.com/fr-FR/rejoindre-sii",
    }),
    ("IT LINK", {
        "tags": ["Embarqué", "IoT", "Capteurs", "Firmware"],
        "taille": "ETI",
        "priorite": 1,
        "desc": "Spécialiste des systèmes connectés et embarqués à Brest : capteurs, électronique, protocoles embarqués et logiciels bas niveau.",
        "site": "https://www.itlink.fr",
        "careers": "https://www.itlink.fr/carrieres/",
    }),
    ("EXPLEO", {
        "tags": ["Ingénierie", "Naval", "Qualité", "Embarqué"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Expleo au Relecq-Kerhuon : ingénierie navale et défense, intégration systèmes complexes, essais et contrôle non destructif.",
        "site": "https://expleo.com",
        "careers": "https://expleo.com/global/en/careers/",
    }),
    ("ASSYSTEM", {
        "tags": ["Énergie", "Contrôle-Commande", "Physique", "Sûreté"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Assystem à Brest : ingénierie des systèmes complexes, sûreté, instrumentation nucléaire/défense et électricité industrielle.",
        "site": "https://www.assystem.com/fr/",
        "careers": "https://www.assystem.com/fr/carrieres/",
    }),
    ("APAVE NON DESTRUCTIVE", {
        "tags": ["CND", "Ultrasons", "Physique", "Métrologie"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Apave NDT à Gouesnou (≤ 20 min de Plouédern) : contrôle non destructif (ultrasons, radiographie, courants de Foucault, magnétoscopie).",
        "site": "https://www.apave.com",
        "careers": "https://www.apave.com/fr-FR/Nous-rejoindre",
    }),
    ("GE MEDICAL", {
        "tags": ["Physique Médicale", "Imagerie", "Électronique", "Instrumentation"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "GE HealthCare à Brest : imagerie médicale (IRM, rayons X, ultrasons), instrumentation électronique de précision et physique appliquée.",
        "site": "https://www.gehealthcare.fr",
        "careers": "https://careers.gehealthcare.com",
    }),
    ("SIEMENS", {
        "tags": ["Automatisme", "Instrumentation", "Énergie", "Capteurs"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Siemens à Gouesnou : automatismes industriels, instrumentation, contrôle-commande et efficacité énergétique.",
        "site": "https://www.siemens.com/fr/fr.html",
        "careers": "https://www.siemens.com/fr/fr/entreprise/carrieres.html",
    }),
    ("SCHNEIDER ELECTRIC", {
        "tags": ["Énergie", "Électrotechnique", "Automatisme"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "Gestion d'énergie et automatismes industriels à Brest.",
        "site": "https://www.se.com/fr/fr/",
        "careers": "https://www.se.com/fr/fr/about-us/careers/overview.jsp",
    }),
    ("GRID SOLUTIONS", {
        "tags": ["Énergie", "Haute Tension", "Électrotechnique"],
        "taille": "Grand groupe",
        "priorite": 1,
        "desc": "GE Vernova Grid Solutions à Brest : équipements haute tension, réseaux électriques et automatismes énergie.",
        "site": "https://www.gevernova.com",
        "careers": "https://jobs.gevernova.com",
    }),
    ("TECHNIQUES ET MATERIELS MAGNETIQUES", {
        "tags": ["Magnétisme", "Bobinage", "Électronique", "Transformateurs"],
        "taille": "PME",
        "priorite": 1,
        "desc": "Conception à Brest de transformateurs, selfs, inductances et composants magnétiques sur mesure pour électronique de puissance et défense.",
        "site": "https://www.tmm-brest.com",
        "careers": "https://www.tmm-brest.com",
    }),
    ("AIRWELL", {
        "tags": ["Thermique", "Énergie", "Régulation"],
        "taille": "PME",
        "priorite": 2,
        "desc": "Systèmes thermiques, thermodynamiques et régulation énergétique à Plabennec (≤ 20 min de Plouédern).",
        "site": "https://www.airwell.com",
        "careers": "https://www.airwell.com",
    }),
    ("EKIUM", {
        "tags": ["Automatisme", "Électrotechnique", "Instrumentation"],
        "taille": "ETI",
        "priorite": 2,
        "desc": "Ekium à Brest : ingénierie automatismes, électricité industrielle, instrumentation et contrôle-commande.",
        "site": "https://www.ekium.eu",
        "careers": "https://www.ekium.eu/carrieres/",
    }),
    ("INGELIANCE", {
        "tags": ["Ingénierie", "Naval", "Énergie", "Mécanique"],
        "taille": "ETI",
        "priorite": 2,
        "desc": "Ingeliance Technologies à Brest : ingénierie navale, calculs de structure/thermique et systèmes industriels.",
        "site": "https://www.ingeliance.com",
        "careers": "https://www.ingeliance.com/carrieres/",
    }),
    ("EURO PROCESS", {
        "tags": ["Électronique", "Cartes PCB", "Prototypage"],
        "taille": "Petite entreprise",
        "priorite": 2,
        "desc": "Bureau d'études et fabrication électronique à Brest : conception/câblage PCB et petites séries.",
        "site": "https://www.euro-process.fr",
        "careers": "https://www.euro-process.fr",
    }),
]

MAJOR_NAME_KEYWORDS = (
    "THALES", "NAVAL", "EXAIL", "IFREMER", "ZF AUTOCRUISE", "UNSEENLABS", "EXXELIA",
    "HENSOLDT", "SERCEL", "CNRS", "ENSTA", "IMT", "UNIVERSITE DE BREST", "ACTIA",
    "GRASS VALLEY", "SHADOW ROBOT", "JABIL", "PROTECNO", "DETI", "ROBOPL", "OCEAN DATA",
    "INEO DEFENSE", "CS GROUP", "AKKODIS", "CAPGEMINI", "ALTRAN", "SEGULA", "ALTEN",
    "SII", "IT LINK", "EXPLEO", "ASSYSTEM", "APAVE NON DESTRUCTIVE", "GE MEDICAL",
    "ELECTRONIQUE", "EMBARQUE", "PHOTONIQUE", "OPTIQUE", "ROBOTIQUE", "INSTRUMENTATION",
    "ACOUSTIQUE", "MAGNETIQUE", "HYDRODYNAMIQUE", "CAPTEUR",
)

# Exclusions fermes contre la pollution agro / sante / BTP / commerce / associations dans NAF 72.19Z, 71.12B, etc.
COMPANY_EXCLUDE_KEYWORDS = (
    "INSERM", "INRAE", "ANSES", "CTIFL", "VEGENOV", "HEMARINA", "ADERVER", "ACDT", "ANID",
    "PHARMHOUEST", "EDUSANTE", "BIOTHERMIE", "INSTITUT TECHN DE L'AGRICULTURE", "INSTITUT NATIONAL DE LA SANTE",
    "CHIRURGIE", "DIABETOLOGIE", "DERMATOLOGIE", "VETERINAIRE", "MEDICALE SUPERIEURE", "COOPERER EN SANTE",
    "UFOLOGIQUE", "REFRAINS DU BOUT DU MONDE", "ENFANTS CASK", "SROKASHOP", "EQUIDECLIC", "FEDEOUEST",
    "BOULANGER", "CUISIN", "CHAUFFEUR", "PLOMBIER", "MENUIS", "COIFFEUR", "CARISTE", "MACON",
    "CHARPENTE", "TOITURE", "CARRELAGE", "ASSECHEMENT BRETAGNE", "PEINTRE",
    "BIOTOPE", "FONDASOL", "SOCOTEC", "BTP CONSULTANTS", "QUALICONSULT", "GINGER CEBTP",
    "URBANIS", "STELLIANT", "SAFEGE", "ARTELIA", "INGEROP", "OTEIS", "ACCEO", "CITEMETRIE",
    "SEMBREIZH", "FOURE LAGADEC", "AC ENVIRONNEMENT", "DEKRA", "QUARDINA", "TPF INGENIERIE",
    "EGIS VILLES", "CAP INGELEC", "DATAGEO", "ORISHA", "SILAEXPERT", "ABSYS CYBORG",
    "APAVE EXPLOITATION", "APAVE INFRASTRUCTURES", "BUREAU VERITAS EXPLOITATION",
    "BUREAU VERITAS CONSTRUCTION", "FRANCE ACCOMPAGNATEUR", "CEDRE", "IRD",
    "BEKER", "ABIVEN", "MANSOURATI", "DEVAUCHELLE", "GRANDMONTAGNE", "DONNASCOSA", "LE BEC",
)

SPONTANEOUS_EXCLUDE_PATTERNS: tuple[str, ...] = tuple(
    re.escape(k) for k in COMPANY_EXCLUDE_KEYWORDS
) + (
    r"(?<![A-Z0-9])CESI(?![A-Z0-9])",
    r"(?<![A-Z0-9])SCE(?![A-Z0-9])",
    r"(?<![A-Z0-9])OTV(?![A-Z0-9])",
    r"CONSEIL EXPERTISES TERRITOIRES",
    r"PREPARATION-ISFP",
    r"BOONDMANAGER",
    r"NEXT DECISION",
    r"WE\+",
    r"CATAMANIA",
    r"POLYMONT",
    r"CGI FRANCE",
    r"SOPRA STERIA",
    r"INETUM",
    r"INFOTEL",
    r"RANDSTAD DIGITAL",
    r"ZENIKA",
    r"CHAPSVISION",
    r"BULL SAS",
    r"QUENEA",
)
_SPONTANEOUS_EXCLUDE_RE = re.compile("|".join(SPONTANEOUS_EXCLUDE_PATTERNS))
SPONTANEOUS_MIN_SCORE = 86

# (keyword, score, reason_fr, extra_tags_opt, site_opt, careers_opt)
SPONTANEOUS_TARGETS: tuple[tuple[str, int, str, list[str] | None, str | None, str | None], ...] = (
    ("THALES", 98, "Top cible Brest : radar/sonar, systèmes embarqués temps réel, RF et traitement du signal — très fort volume de stages ingénieur.", None, None, None),
    ("NAVAL GROUP", 97, "Brest : systèmes embarqués navals, énergie/propulsion, capteurs et essais — incontournable en stage GPSE.", None, None, None),
    ("EXAIL", 97, "Brest/Guipavas : drones sous-marins (AUV/ROV), sonar, centrales inertielles, optique et électronique embarquée — fit parfait GPSE.", None, None, None),
    ("IFREMER", 97, "Plouzané : instrumentation océanographique, capteurs (optodes), acoustique ADCP et physique marine — très ouvert aux stages ingénieur.", None, None, None),
    ("ZF AUTOCRUISE", 96, "Plouzané : R&D radars 77 GHz ADAS, antennes hyperfréquences et électronique embarquée — ultra pertinent GPSE.", None, None, None),
    ("UNSEENLABS", 96, "Brest : détection RF spatiale sur nanosatellites, physique RF et traitement du signal — pépite haute tech.", None, None, None),
    ("EXXELIA", 95, "Locmaria-Plouzané (ex-Eurofarad) : composants électroniques haute fiabilité (spatial/défense) — physique des matériaux et électronique.", None, None, None),
    ("HENSOLDT NEXEYA", 95, "Brest : calculateurs embarqués, électronique de puissance/défense et bancs de test — très accessible en spontanée.", None, None, None),
    ("SERCEL", 95, "Brest : acoustique, hydrophones, capteurs géophysiques et électronique d'acquisition sous-marine.", None, None, None),
    ("CNRS", 95, "Laboratoires publics à Brest/Plouzané (Lab-STICC, OPTIMAG, LOPS) : recherche en photonique, RF, embarqué et physique.", None, None, None),
    ("ENSTA", 94, "Brest : labos IRDL / Lab-STICC en robotique autonome, acoustique, matériaux et énergétique navale — excellent pour stages GPSE.", None, None, None),
    ("IMT ATLANTIQUE", 94, "Plouzané : recherche en micro-ondes/RF, optique-photonique et systèmes embarqués critiques.", None, None, None),
    ("INSTITUT MINES-TELECOM", 94, "Plouzané (IMT Atlantique) : laboratoires micro-ondes/RF, optique-photonique et systèmes embarqués critiques.", None, None, None),
    ("UNIVERSITE DE BREST", 93, "UBO (Brest/Plouzané) : labos OPTIMAG, Lab-STICC et IUEM en physique, magnétisme, optique et capteurs.", None, None, None),
    ("FRANCE ENERGIES MARINES", 93, "Plouzané : instrumentation offshore, physique des énergies marines renouvelables, capteurs et modélisation.", None, None, None),
    ("INEO DEFENSE", 93, "Saint-Martin-des-Champs (Morlaix, 30–45 min) : systèmes RF/télécoms militaires, antennes et électronique défense.", None, None, None),
    ("ACTIA AUTOMOTIVE", 92, "Brest : conception hardware/firmware embarqué, bus CAN et bancs de test véhicule.", None, None, None),
    ("GRASS VALLEY", 92, "Plouzané : R&D électronique, FPGA/VHDL et traitement signal vidéo temps réel.", None, None, None),
    ("SHADOW ROBOT", 91, "Brest : robotique dextre, capteurs tactiles, mécatronique et contrôle-commande.", None, None, None),
    ("CAPGEMINI ENGINEERING", 91, "Brest : pôle R&D systèmes embarqués, électronique, bancs d'essais et physique appliquée.", None, None, None),
    ("ALTRAN", 91, "Capgemini Engineering Brest : R&D systèmes embarqués, électronique et calcul physique.", None, None, None),
    ("JABIL", 91, "Brest : industrialisation cartes électroniques complexes, tests fonctionnels et métrologie.", None, None, None),
    ("PROTECNO", 90, "Brest : bureau d'études et prototypage de cartes électroniques PCB — PME réactive en spontanée.", None, None, None),
    ("DETI", 90, "Brest : conception électronique sur mesure et systèmes embarqués industriels — bon format PME.", None, None, None),
    ("OCEAN DATA LAB", 90, "Locmaria-Plouzané : physique océanographique satellitaire, télédétection RF/optique et calibration.", None, None, None),
    ("ROBOPL", 90, "Brest : robots d'inspection CND par ultrasons et capteurs embarqués — PME mécatronique idéale.", None, None, None),
    ("CS GROUP", 90, "Plouzané : systèmes critiques temps réel, capteurs et fusion radar/défense.", None, None, None),
    ("AKKODIS", 89, "Brest : ingénierie embarquée C/VHDL, électronique et essais défense/énergie.", None, None, None),
    ("SEGULA", 89, "Brest : bureaux d'études en énergie, automatisme, électronique et simulation physique.", None, None, None),
    ("ALTEN", 89, "Brest : ingénierie systèmes embarqués, électronique et validation matériel.", None, None, None),
    ("SII", 89, "Brest : systèmes embarqués temps réel et traitement du signal défense/naval.", None, None, None),
    ("IT LINK", 89, "Brest : capteurs intelligents, IoT industriel, firmware et électronique embarquée.", None, None, None),
    ("EXPLEO", 88, "Le Relecq-Kerhuon (≤ 20 min de Plouédern) : ingénierie navale, essais et contrôle non destructif.", None, None, None),
    ("ASSYSTEM", 88, "Brest : sûreté, instrumentation et contrôle-commande industriel/défense.", None, None, None),
    ("APAVE NON DESTRUCTIVE", 88, "Gouesnou (≤ 20 min) : contrôle non destructif (ultrasons, radiographie, courants de Foucault) — très appliqué physique.", None, None, None),
    ("GE MEDICAL", 88, "Brest : instrumentation d'imagerie médicale (rayons X, ultrasons, IRM) et physique appliquée.", None, None, None),
    ("SIEMENS", 87, "Gouesnou (≤ 20 min) : automatismes industriels, instrumentation et mesure énergétique.", None, None, None),
    ("SCHNEIDER ELECTRIC", 87, "Brest : électrotechnique, régulation énergie et automatisme industriel.", None, None, None),
    ("GRID SOLUTIONS", 87, "Brest : équipements haute tension, réseaux électriques et automatismes énergie.", None, None, None),
    ("TECHNIQUES ET MATERIELS MAGNETIQUES", 87, "Brest : composants magnétiques et électronique de puissance sur mesure — PME spécialisée.", None, None, None),
    ("AIRWELL", 87, "Plabennec (≤ 20 min) : systèmes thermodynamiques et régulation électronique.", None, None, None),
    ("EKIUM", 87, "Brest : automatismes, électricité industrielle et instrumentation process.", None, None, None),
    ("INGELIANCE", 87, "Brest : études mécaniques, thermiques et systèmes industriels/navals.", None, None, None),
    ("EURO PROCESS", 86, "Brest : bureau d'études PCB et intégration électronique.", None, None, None),
)

_SIZE_RANK: dict[str, int] = {
    "53": 10, "52": 9, "51": 8, "42": 7, "41": 6, "32": 5, "31": 4, "22": 3, "21": 2, "12": 1, "11": 0,
}

_GROUP_ALIASES: tuple[tuple[str, str], ...] = (
    ("THALES", "THALES"),
    ("NAVAL GROUP", "NAVAL GROUP"),
    ("EXAIL", "EXAIL"),
    ("IFREMER", "IFREMER"),
    ("ZF AUTOCRUISE", "ZF AUTOCRUISE"),
    ("UNSEENLABS", "UNSEENLABS"),
    ("EXXELIA", "EXXELIA"),
    ("HENSOLDT NEXEYA", "HENSOLDT NEXEYA"),
    ("SERCEL", "SERCEL"),
    ("CENTRE NATIONAL DE LA RECHERCHE SCIENTIFIQUE", "CNRS"),
    ("CNRS", "CNRS"),
    ("ENSTA", "ENSTA"),
    ("INSTITUT MINES-TELECOM", "IMT ATLANTIQUE"),
    ("IMT ATLANTIQUE", "IMT ATLANTIQUE"),
    ("UNIVERSITE DE BREST", "UBO"),
    ("FRANCE ENERGIES MARINES", "FEM"),
    ("INEO DEFENSE", "INEO DEFENSE"),
    ("ACTIA AUTOMOTIVE", "ACTIA"),
    ("GRASS VALLEY", "GRASS VALLEY"),
    ("SHADOW ROBOT", "SHADOW ROBOT"),
    ("CAPGEMINI ENGINEERING", "CAPGEMINI ENGINEERING"),
    ("ALTRAN", "CAPGEMINI ENGINEERING"),
    ("JABIL", "JABIL"),
    ("AKKODIS", "AKKODIS"),
    ("SEGULA", "SEGULA"),
    ("ALTEN", "ALTEN"),
    ("SII", "SII"),
    ("SOCIETE POUR L'INFORMATIQUE INDUSTRIELLE", "SII"),
    ("IT LINK", "IT LINK"),
    ("EXPLEO", "EXPLEO"),
    ("ASSYSTEM", "ASSYSTEM"),
    ("APAVE NON DESTRUCTIVE", "APAVE NDT"),
    ("GE MEDICAL", "GE MEDICAL"),
    ("SIEMENS", "SIEMENS"),
    ("SCHNEIDER ELECTRIC", "SCHNEIDER ELECTRIC"),
)


def _norm(txt: str | None) -> str:
    s = unicodedata.normalize("NFKD", txt or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " " .join(s.upper().split())


def _word_match(kw: str, norm_name: str) -> bool:
    return bool(re.search(rf"(?<![A-Z0-9]){re.escape(kw)}(?![A-Z0-9])", norm_name))


def _match_flagship(name: str) -> dict[str, Any] | None:
    n = _norm(name)
    for kw, prof in FLAGSHIP_PROFILES:
        if _word_match(kw, n):
            return prof
    return None


def _spontaneous_group_key(name: str) -> str:
    n = _norm(name)
    for kw, grp in _GROUP_ALIASES:
        if _word_match(kw, n):
            return grp
    return n


def _match_spontaneous_target(name: str):
    n = _norm(name)
    if _SPONTANEOUS_EXCLUDE_RE.search(n):
        return None
    for row in SPONTANEOUS_TARGETS:
        if _word_match(row[0], n):
            return row
    return None


def refresh_spontaneous_recommendations(cur) -> dict[str, Any]:
    """Curate top GPSE companies for spontaneous internship applications (1 best site per group)."""
    cur.execute(
        """
        SELECT id, nom, zone, trajet_tranche, distance_km, code_naf, tranche_effectif,
               url_carrieres, site_web, statut
        FROM entreprises
        """
    )
    rows = [dict(r) for r in cur.fetchall()]
    winners: dict[tuple[str, str], tuple[tuple[Any, ...], dict[str, Any]]] = {}

    trajet_order = {"<=20min": 3, "20-30min": 2, "30-45min": 1}
    for r in rows:
        target = _match_spontaneous_target(r["nom"])
        if not target or target[1] < SPONTANEOUS_MIN_SCORE:
            continue
        _, score, reason, tags, site, careers = target
        grp = _spontaneous_group_key(r["nom"])
        rank = (
            trajet_order.get(r.get("trajet_tranche") or "", 0),
            1 if r.get("url_carrieres") else 0,
            _SIZE_RANK.get(str(r.get("tranche_effectif") or ""), -1),
            -(float(r["distance_km"]) if r.get("distance_km") is not None else 999.0),
            -r["id"],
        )
        key = (r["zone"], grp)
        if key not in winners or rank > winners[key][0]:
            winners[key] = (rank, {
                "id": r["id"],
                "zone": r["zone"],
                "score": score,
                "reason": reason,
                "tags": tags,
                "site": site,
                "careers": careers,
            })

    winner_ids = {v[1]["id"] for v in winners.values()}
    if winner_ids:
        cur.execute(
            """
            UPDATE entreprises SET
                spontanee_recommandee = FALSE,
                spontanee_score = NULL,
                spontanee_raison = NULL,
                updated_at = NOW()
            WHERE spontanee_recommandee = TRUE
              AND id != ALL(%s)
              AND statut IN ('Non contactée', 'Écartée')
            """,
            (list(winner_ids),),
        )
    else:
        cur.execute(
            """
            UPDATE entreprises SET
                spontanee_recommandee = FALSE,
                spontanee_score = NULL,
                spontanee_raison = NULL,
                updated_at = NOW()
            WHERE spontanee_recommandee = TRUE
              AND statut IN ('Non contactée', 'Écartée')
            """
        )

    for _, info in winners.values():
        cur.execute(
            """
            UPDATE entreprises SET
                spontanee_recommandee = TRUE,
                spontanee_score = %s,
                spontanee_raison = %s,
                domaine_tags = COALESCE(%s, domaine_tags),
                site_web = COALESCE(NULLIF(site_web, ''), %s),
                url_carrieres = COALESCE(NULLIF(url_carrieres, ''), %s),
                updated_at = NOW()
            WHERE id = %s
            """,
            (
                info["score"],
                info["reason"],
                info["tags"],
                info["site"],
                info["careers"],
                info["id"],
            ),
        )

    by_zone: dict[str, int] = {}
    for _, info in winners.values():
        by_zone[info["zone"]] = by_zone.get(info["zone"], 0) + 1
    return {"total_spontanees": len(winner_ids), "par_zone": by_zone}


def _size_bucket(cat_ent: str | None, tranche: str | None, flagship: dict[str, Any] | None) -> tuple[str, int]:
    if flagship:
        return flagship["taille"], flagship["priorite"]
    if cat_ent == "GE" or tranche in {"51", "52", "53"}:
        return "Grand groupe", 1
    if cat_ent == "ETI" or tranche in {"32", "41", "42"}:
        return "ETI", 1
    if tranche in {"21", "22", "31"}:
        return "PME", 2
    return "Petite entreprise", 3


def _build_description(
    naf: str,
    naf_desc: str,
    effectif_label: str,
    ville: str,
    cat_ent: str | None,
    flagship: dict[str, Any] | None,
) -> str:
    if flagship:
        return f"{flagship['desc']} ({effectif_label} · {ville} · NAF {naf})."
    size_txt = f"{cat_ent} · " if cat_ent in {"GE", "ETI"} else ""
    return f"{naf_desc}. Structure {size_txt}{effectif_label} implantée à {ville} (NAF {naf})."


def _fetch_sirene_page(
    client: httpx.Client,
    lat: float,
    lon: float,
    naf_codes: str,
    tranches: str,
    page: int,
) -> dict[str, Any]:
    params = {
        "lat": lat,
        "long": lon,
        "radius": 50,
        "etat_administratif": "A",
        "activite_principale": naf_codes,
        "tranche_effectif_salarie": tranches,
        "per_page": 25,
        "page": page,
        "limite_matching_etablissements": 10,
    }
    for attempt in range(3):
        resp = client.get(SIRENE_NEAR_URL, params=params)
        if resp.status_code == 429:
            time.sleep(1.5 * (attempt + 1))
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()
    return {}


def _upsert_company(cur, row: dict[str, Any]) -> None:
    cur.execute(
        """
        INSERT INTO entreprises (
            siret, siren, nom, nom_commercial, zone, ville, code_postal, adresse,
            lat, lon, trajet_tranche, distance_km, code_naf, libelle_naf,
            tranche_effectif, effectif_label, taille_categorie, domaine_tags,
            priorite, description, site_web, url_carrieres, url_lba, lba_potentiel,
            source, updated_at
        )
        VALUES (
            %(siret)s, %(siren)s, %(nom)s, %(nom_commercial)s, %(zone)s, %(ville)s, %(code_postal)s, %(adresse)s,
            %(lat)s, %(lon)s, %(trajet_tranche)s, %(distance_km)s, %(code_naf)s, %(libelle_naf)s,
            %(tranche_effectif)s, %(effectif_label)s, %(taille_categorie)s, %(domaine_tags)s,
            %(priorite)s, %(description)s, %(site_web)s, %(url_carrieres)s, %(url_lba)s, %(lba_potentiel)s,
            %(source)s, NOW()
        )
        ON CONFLICT (siret) DO UPDATE SET
            siren = COALESCE(EXCLUDED.siren, entreprises.siren),
            nom = EXCLUDED.nom,
            nom_commercial = COALESCE(EXCLUDED.nom_commercial, entreprises.nom_commercial),
            zone = EXCLUDED.zone,
            ville = COALESCE(EXCLUDED.ville, entreprises.ville),
            code_postal = COALESCE(EXCLUDED.code_postal, entreprises.code_postal),
            adresse = COALESCE(EXCLUDED.adresse, entreprises.adresse),
            lat = COALESCE(EXCLUDED.lat, entreprises.lat),
            lon = COALESCE(EXCLUDED.lon, entreprises.lon),
            trajet_tranche = COALESCE(EXCLUDED.trajet_tranche, entreprises.trajet_tranche),
            distance_km = COALESCE(EXCLUDED.distance_km, entreprises.distance_km),
            code_naf = COALESCE(EXCLUDED.code_naf, entreprises.code_naf),
            libelle_naf = COALESCE(EXCLUDED.libelle_naf, entreprises.libelle_naf),
            tranche_effectif = COALESCE(EXCLUDED.tranche_effectif, entreprises.tranche_effectif),
            effectif_label = COALESCE(EXCLUDED.effectif_label, entreprises.effectif_label),
            taille_categorie = COALESCE(EXCLUDED.taille_categorie, entreprises.taille_categorie),
            domaine_tags = COALESCE(EXCLUDED.domaine_tags, entreprises.domaine_tags),
            priorite = LEAST(entreprises.priorite, EXCLUDED.priorite),
            description = COALESCE(NULLIF(entreprises.description, ''), EXCLUDED.description),
            site_web = COALESCE(NULLIF(entreprises.site_web, ''), EXCLUDED.site_web),
            url_carrieres = COALESCE(NULLIF(entreprises.url_carrieres, ''), EXCLUDED.url_carrieres),
            updated_at = NOW()
        """,
        row,
    )


def _sync_sirene_zone(
    cur,
    client: httpx.Client,
    zone_code: str,
    zone_data: dict[str, Any],
    naf_dict: dict[str, tuple[str, list[str]]],
    require_major: bool,
) -> int:
    count = 0
    lat0, lon0 = float(zone_data["lat"]), float(zone_data["lon"])
    iso20 = zone_data["iso20_geojson"]
    iso30 = zone_data["iso30_geojson"]
    iso45 = zone_data["iso45_geojson"]
    naf_codes = ",".join(naf_dict.keys())
    tranches = "32,41,42,51,52,53" if require_major else TRANCHES_GE_10

    page = 1
    max_pages = 30
    while page <= max_pages:
        payload = _fetch_sirene_page(client, lat0, lon0, naf_codes, tranches, page)
        results = payload.get("results") or []
        if not results:
            break
        total_pages = min(int(payload.get("total_pages") or 1), max_pages)

        for comp in results:
            cat_ent = comp.get("categorie_entreprise")
            comp_name = (comp.get("nom_complet") or comp.get("nom_raison_sociale") or "").strip()
            comp_norm = _norm(comp_name)
            if not comp_name or any(bad in comp_norm for bad in COMPANY_EXCLUDE_KEYWORDS):
                continue

            flagship = _match_flagship(comp_name)
            if not flagship and str(comp.get("nature_juridique") or "") == "1000":
                continue
            if require_major:
                if not flagship and cat_ent not in {"GE", "ETI"} and not any(k in comp_norm for k in MAJOR_NAME_KEYWORDS):
                    continue

            comp_tr = str(comp.get("tranche_effectif_salarie") or "NN")
            for est in comp.get("matching_etablissements") or []:
                if est.get("etat_administratif") != "A":
                    continue
                siret = (est.get("siret") or "").strip()
                if not siret:
                    continue
                try:
                    elat = float(est.get("latitude"))
                    elon = float(est.get("longitude"))
                except (TypeError, ValueError):
                    continue

                trajet = classify_travel_time(elon, elat, iso20, iso30, iso45)
                if not trajet:
                    continue

                local_tr = est.get("tranche_effectif_salarie") or "NN"
                if local_tr not in VALID_LOCAL_TRANCHES:
                    if not flagship and not (local_tr == "NN" and comp_tr in VALID_LOCAL_TRANCHES):
                        continue

                naf = est.get("activite_principale") or comp.get("activite_principale") or ""
                if naf not in naf_dict:
                    naf = comp.get("activite_principale") or naf
                naf_desc, tags = naf_dict.get(naf, ("Activité scientifique, électronique ou d'ingénierie", ["GPSE"]))
                if flagship:
                    tags = flagship["tags"]

                eff_tr = local_tr if local_tr in VALID_LOCAL_TRANCHES else (comp_tr if comp_tr in VALID_LOCAL_TRANCHES else "NN")
                eff_label = EFFECTIF_LABELS.get(eff_tr, "Effectif site N/C")
                taille_cat, prio = _size_bucket(cat_ent, eff_tr, flagship)
                ville = (est.get("libelle_commune") or "").title()
                cp = est.get("code_postal") or ""
                adresse = est.get("adresse") or ""
                dist = haversine_km(lat0, lon0, elat, elon)

                row = {
                    "siret": siret,
                    "siren": comp.get("siren") or siret[:9],
                    "nom": comp_name,
                    "nom_commercial": est.get("nom_commercial"),
                    "zone": zone_code,
                    "ville": ville,
                    "code_postal": cp,
                    "adresse": adresse,
                    "lat": elat,
                    "lon": elon,
                    "trajet_tranche": trajet,
                    "distance_km": dist,
                    "code_naf": naf,
                    "libelle_naf": naf_desc,
                    "tranche_effectif": eff_tr,
                    "effectif_label": eff_label,
                    "taille_categorie": taille_cat,
                    "domaine_tags": tags,
                    "priorite": prio,
                    "description": _build_description(naf, naf_desc, eff_label, ville, cat_ent, flagship),
                    "site_web": flagship["site"] if flagship else None,
                    "url_carrieres": flagship["careers"] if flagship else None,
                    "url_lba": None,
                    "lba_potentiel": False,
                    "source": "sirene",
                }
                _upsert_company(cur, row)
                count += 1

        if page >= total_pages:
            break
        page += 1
        time.sleep(0.18)

    return count


def sync_all_companies(cur, force_refresh_zones: bool = False) -> dict[str, Any]:
    """Synchronize IGN 20/30/45-min isochrones and SIRENE GPSE establishments around Plouedern."""
    zones = ensure_zones_isochrones(cur, force_refresh=force_refresh_zones)
    summary: dict[str, Any] = {"zones": {}}

    with httpx.Client(timeout=25.0, headers={"User-Agent": "Homelab-GPSE-Radar/1.0"}) as client:
        for zcode in ZONES:
            zdata = zones[zcode]
            core_cnt = _sync_sirene_zone(cur, client, zcode, zdata, CORE_GPSE_NAF, require_major=False)
            major_cnt = _sync_sirene_zone(cur, client, zcode, zdata, MAJOR_GPSE_NAF, require_major=True)
            summary["zones"][zcode] = {
                "sirene_core_upserts": core_cnt,
                "sirene_major_upserts": major_cnt,
            }

    summary["spontanees"] = refresh_spontaneous_recommendations(cur)

    cur.execute(
        """
        SELECT zone, trajet_tranche, COUNT(*)::int AS total,
               SUM(CASE WHEN priorite = 1 THEN 1 ELSE 0 END)::int AS prio1
        FROM entreprises
        GROUP BY zone, trajet_tranche
        ORDER BY zone, trajet_tranche
        """
    )
    summary["db_totals"] = [dict(r) for r in cur.fetchall()]
    return summary
