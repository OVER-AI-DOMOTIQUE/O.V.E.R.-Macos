# -*- coding: utf-8 -*-
"""Plateforme (plateforme.py) : ce qui dépend du système est rangé au même endroit.

- Profil Mac (par défaut) : les textes du moteur restent ceux d'avant (« le Mac », « macOS », ⌘).
- Profils Windows et Linux (OVER_PLATEFORME) : aucun texte du moteur ne dit « Mac », « macOS » ou « ⌘ »
  (consigne du modèle, aide, paramètres, actions) : une future version pour ces systèmes n'aura pas de
  texte à corriger dans le moteur.
- Aucun module ne teste le système lui-même (sys.platform seulement dans plateforme.py).
- plateforme.remplacer : patient quand un fichier est tenu ouvert (cas de Windows), simple ailleurs.

Chaque profil est essayé dans un processus à part, avec des données dans un dossier temporaire.
Usage : python test_plateforme.py DOSSIER_PROJET_SOURCE
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

SOURCE = os.path.abspath(sys.argv[1])
sys.dont_write_bytecode = True
racine = tempfile.mkdtemp(prefix="essai-plateforme-")
reussis, rates = [], []


def verifier(condition, nom, detail=""):
    (reussis if condition else rates).append(nom)
    print(("  ok   " if condition else "  RATÉ ") + nom + ("" if condition else f"   → {str(detail)[:300]}"))


# Ce que chaque profil fait dire au moteur (rien n'est chargé : ni modèle, ni voix)
SCRIPT = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
import plateforme, identite, actions, noyau
from parametres import Parametres
textes = {
    "consigne_terminal": identite.texte_pour_consigne(True, True, True),
    "consigne_application": identite.texte_pour_consigne(True, True, True, plateforme.INTERFACE_APPLICATION),
    "actions": actions.consigne_actions(),
    "aide": "\n".join(a + " " + b for nom in dir(noyau) if nom.startswith("LIGNES_AIDE")
                      for a, b in getattr(noyau, nom)),
    "parametres": "\n".join(" ".join(ligne) for ligne in
                            Parametres(os.path.join(os.environ["OVER_DONNEES"], "parametres.json")).lignes_affichage()),
}
print(json.dumps({"profil": plateforme.PROFIL.nom, "textes": textes}))
'''


def textes_du_profil(profil):
    donnees = os.path.join(racine, profil or "defaut")
    os.makedirs(donnees, exist_ok=True)
    environnement = dict(os.environ, OVER_DONNEES=donnees)
    environnement.pop("OVER_PLATEFORME", None)
    if profil:
        environnement["OVER_PLATEFORME"] = profil
    resultat = subprocess.run([sys.executable, "-B", "-c", SCRIPT, SOURCE], capture_output=True, text=True,
                              env=environnement, timeout=120)
    try:
        return json.loads(resultat.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"profil": None, "textes": {}, "erreur": resultat.stderr[-800:]}


MOTS_DU_MAC = re.compile(r"\bMac\b|macOS|⌘")

# --- 1. Profil Mac : les textes d'avant -----------------------------------------------------------------
mac = textes_du_profil("")
textes = mac["textes"]
verifier(mac["profil"] == "mac", "sans OVER_PLATEFORME : profil Mac", mac.get("erreur", mac["profil"]))
verifier("dans le Terminal du Mac" in textes.get("consigne_terminal", ""), "Mac : « Tu tournes en local, dans le Terminal du Mac »")
verifier("dans l'application O.V.E.R. pour Mac" in textes.get("consigne_application", ""),
         "Mac : « dans l'application O.V.E.R. pour Mac »")
verifier("agir sur le Mac (ouvrir des apps et des sites, son, minuteurs, rappels)" in textes.get("consigne_terminal", "")
         and "(voix de macOS)" in textes.get("consigne_terminal", ""), "Mac : capacités dites comme avant")
verifier(textes.get("actions", "").startswith("Actions sur le Mac : "), "Mac : consigne des actions inchangée")
verifier("(application : ⌘,)" in textes.get("aide", "") and "reconnaissance du micro sur le Mac" in textes.get("aide", ""),
         "Mac : aide inchangée (⌘,)")
verifier("(voix principale : Thomas)" in textes.get("parametres", "")
         and "ta session macOS" in textes.get("parametres", ""), "Mac : paramètres inchangés")

# --- 2. Autres profils : plus aucun mot du Mac ----------------------------------------------------------
for profil, machine in (("windows", "PC"), ("linux", "PC")):
    autre = textes_du_profil(profil)
    verifier(autre["profil"] == profil, f"{profil} : profil choisi par OVER_PLATEFORME", autre.get("erreur", autre["profil"]))
    for nom, texte in sorted(autre["textes"].items()):
        trouves = sorted(set(MOTS_DU_MAC.findall(texte)))
        verifier(texte and not trouves, f"{profil} : {nom} sans « Mac », « macOS » ni « ⌘ »", trouves)
    verifier(f"agir sur le {machine}" in autre["textes"].get("consigne_terminal", ""),
             f"{profil} : « agir sur le {machine} »")
windows = textes_du_profil("windows")["textes"]
verifier("(application : Ctrl+,)" in windows.get("aide", "") and "Hortense" in windows.get("parametres", ""),
         "windows : raccourcis et voix de Windows")

# --- 3. Le système n'est testé qu'à un seul endroit ------------------------------------------------------
testeurs = sorted(nom for nom in os.listdir(SOURCE) if nom.endswith(".py") and nom != "plateforme.py"
                  and "sys.platform" in open(os.path.join(SOURCE, nom), encoding="utf-8").read())
verifier(not testeurs, "sys.platform seulement dans plateforme.py", testeurs)

# --- 4. Remplacement patient d'un fichier ----------------------------------------------------------------
sys.path.insert(0, SOURCE)
import plateforme  # noqa: E402

source, cible = os.path.join(racine, "nouveau.json"), os.path.join(racine, "donnees.json")
vrai_replace = os.replace
appels = {"n": 0}


def replace_tenu(fois):
    def remplacer(a, b):
        appels["n"] += 1
        if appels["n"] <= fois:
            raise PermissionError("fichier tenu ouvert")
        vrai_replace(a, b)
    return remplacer


try:
    plateforme.SUR_WINDOWS = True
    for fichier in (source, cible):
        with open(fichier, "w") as f:
            f.write(fichier)
    os.replace = replace_tenu(3)
    plateforme.remplacer(source, cible)
    verifier(appels["n"] == 4 and open(cible).read() == source and not os.path.exists(source),
             "Windows : fichier tenu ouvert un instant → remplacé au 4e essai", appels)
    with open(source, "w") as f:
        f.write("x")
    appels["n"] = 0
    os.replace = replace_tenu(100)
    try:
        plateforme.remplacer(source, cible, essais=3)
        verifier(False, "Windows : fichier tenu ouvert trop longtemps → erreur rendue")
    except PermissionError:
        verifier(appels["n"] == 3 and os.path.exists(source), "Windows : fichier tenu ouvert trop longtemps → erreur rendue",
                 appels)
    plateforme.SUR_WINDOWS = False
    appels["n"] = 0
    os.replace = replace_tenu(1)
    try:
        plateforme.remplacer(source, cible)
        verifier(False, "ailleurs : os.replace tout simple (pas de nouvel essai)")
    except PermissionError:
        verifier(appels["n"] == 1, "ailleurs : os.replace tout simple (pas de nouvel essai)", appels)
finally:
    os.replace = vrai_replace

print(f"\n{len(reussis)} réussis, {len(rates)} ratés" + (f" : {rates}" if rates else ""))
shutil.rmtree(racine, True)
sys.exit(1 if rates else 0)
