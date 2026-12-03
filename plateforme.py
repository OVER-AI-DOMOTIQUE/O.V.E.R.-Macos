# -*- coding: utf-8 -*-
"""
Plateforme d'O.V.E.R. — ce qui change d'un système à l'autre, au même endroit.

Le moteur (noyau, conversations, tâches, documents, web, cerveau…) est le même partout. Ce qui
dépend du système est rangé ici, et les modules viennent le chercher au lieu d'écrire « Mac » ou
de tester sys.platform eux-mêmes :
  - les mots montrés à l'utilisateur : « ton Mac », « macOS », les raccourcis (⌘,), où est l'icône ;
  - la voix principale ;
  - ce que le système sait faire (SUR_MAC : voix « say », écoute whisper.cpp compilée sur place,
    actions par open/osascript, ouverture avec la session) ;
  - l'écriture sûre d'un fichier (remplacer).

Aujourd'hui, seul macOS est complet. Les profils Windows et Linux ne contiennent que des MOTS : ils
servent à vérifier, dès maintenant, qu'aucun texte du moteur ne dit « Mac » en dur (essais :
OVER_PLATEFORME=windows). Une future version pour un autre système ajoutera ici son profil complet,
puis son propre code pour la voix, l'écoute et les actions, sans toucher au reste du moteur.

OVER_PLATEFORME=mac|windows|linux force le profil des TEXTES ; ce que le système sait faire suit
toujours le vrai système.
"""

import os
import sys
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Profil:
    """Les mots d'un système, tels qu'O.V.E.R. les dit."""
    nom: str                    # identifiant : mac, windows, linux
    machine: str                # « Mac », « PC »
    ce_machine: str             # « ce Mac », « ce PC » (l'article change avec le mot)
    systeme: str                # « macOS », « Windows »
    editeur_voix: str           # à qui sont les voix du système
    voix_principale: str        # nom complet de la voix française par défaut
    nom_voix_principale: str    # comme on la présente
    touche_parametres: str      # ouvrir les paramètres dans l'application
    touche_micro: str           # parler
    touche_arreter: str         # arrêter une réponse
    touche_ouvrir: str          # ouvrir un document
    lieu_icone: str             # où est l'icône quand O.V.E.R. tourne en arrière-plan
    session: str                # « ta session macOS »
    terminal: str               # interface texte
    application: str            # application de bureau


PROFILS = {
    "mac": Profil(
        nom="mac", machine="Mac", ce_machine="ce Mac", systeme="macOS", editeur_voix="Apple",
        voix_principale="Thomas", nom_voix_principale="Thomas",
        touche_parametres="⌘,", touche_micro="⌘D", touche_arreter="⌘.", touche_ouvrir="⌘O",
        lieu_icone="dans la barre des menus", session="ta session macOS",
        terminal="dans le Terminal du Mac", application="dans l'application O.V.E.R. pour Mac"),
    # Mots seulement (voir en tête) : pas encore de version d'O.V.E.R. pour ces systèmes.
    "windows": Profil(
        nom="windows", machine="PC", ce_machine="ce PC", systeme="Windows", editeur_voix="Microsoft",
        voix_principale="Microsoft Hortense Desktop", nom_voix_principale="Hortense",
        touche_parametres="Ctrl+,", touche_micro="Ctrl+D", touche_arreter="Échap", touche_ouvrir="Ctrl+O",
        lieu_icone="dans la zone de notification", session="ta session Windows",
        terminal="dans l'invite de commandes de Windows", application="dans l'application O.V.E.R. pour Windows"),
    "linux": Profil(
        nom="linux", machine="PC", ce_machine="ce PC", systeme="Linux", editeur_voix="ta distribution",
        voix_principale="", nom_voix_principale="la voix par défaut",
        touche_parametres="Ctrl+,", touche_micro="Ctrl+D", touche_arreter="Échap", touche_ouvrir="Ctrl+O",
        lieu_icone="dans la zone de notification", session="ta session",
        terminal="dans le terminal", application="dans l'application O.V.E.R. pour Linux"),
}


def _systeme_reel():
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32":
        return "windows"
    return "linux"


# Ce que le système sait VRAIMENT faire (jamais forcé : on ne fait pas semblant d'être sur un Mac)
SYSTEME_REEL = _systeme_reel()
SUR_MAC = SYSTEME_REEL == "mac"
SUR_WINDOWS = SYSTEME_REEL == "windows"

# Les mots : ceux du vrai système, ou ceux demandés par OVER_PLATEFORME (essais). Sur un système qui
# n'a pas encore sa version d'O.V.E.R. (Linux pour les essais du moteur), les mots restent ceux du Mac,
# comme avant : le Terminal y sert seulement à développer.
_DEMANDE = os.environ.get("OVER_PLATEFORME", "").strip().lower()
PROFIL = PROFILS.get(_DEMANDE) or PROFILS["mac"]

MACHINE = PROFIL.machine
SYSTEME = PROFIL.systeme
SUR_TA_MACHINE = f"sur ton {PROFIL.machine}"        # « sur ton Mac »
SUR_LA_MACHINE = f"sur le {PROFIL.machine}"         # « sur le Mac »
CE_MACHINE = PROFIL.ce_machine                      # « ce Mac »
VOIX_SYSTEME = f"voix de {PROFIL.systeme}"          # « voix de macOS »
ACTIONS = f"agir sur le {PROFIL.machine} (ouvrir des apps et des sites, son, minuteurs, rappels)"
ACTIONS_COURT = f"actions sur le {PROFIL.machine}"  # « actions sur le Mac »
INTERFACE_TERMINAL = PROFIL.terminal
INTERFACE_APPLICATION = PROFIL.application


def remplacer(source, cible, essais=20):
    """os.replace (remplacement d'un fichier d'un seul coup), patient sous Windows : un antivirus ou
    l'indexation y tiennent parfois un fichier ouvert un court instant (PermissionError). On réessaie
    alors pendant environ 2 s avant d'abandonner. Ailleurs : os.replace, tout simplement."""
    if not SUR_WINDOWS:
        os.replace(source, cible)
        return
    for numero in range(essais):
        try:
            os.replace(source, cible)
            return
        except PermissionError:
            if numero == essais - 1:
                raise
            time.sleep(0.1)
