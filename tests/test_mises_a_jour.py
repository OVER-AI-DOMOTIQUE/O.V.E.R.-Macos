# -*- coding: utf-8 -*-
"""Mises à jour hors App Store (Sparkle) : réglages, scripts et garde-fous, sans rien télécharger.

Vérifie la fiche de Sparkle (version, adresse, empreinte), les réglages communs (app-mac/maj/sparkle.sh),
la lecture de la clé publique, le refus d'une archive à la mauvaise empreinte, les clés de sécurité
écrites dans Info.plist par construire_app.sh, les notes de version, le web.config du serveur et le
code Swift (Sparkle seulement dans la version DMG). Travaille dans un dossier temporaire.

Usage : python test_mises_a_jour.py DOSSIER_PROJET_SOURCE
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

SOURCE = os.path.abspath(sys.argv[1])
APP_MAC = os.path.join(SOURCE, "app-mac")
sys.dont_write_bytecode = True
racine = tempfile.mkdtemp(prefix="essai-maj-")
reussis, rates = [], []


def verifier(condition, nom, detail=""):
    (reussis if condition else rates).append(nom)
    print(("  ok   " if condition else "  RATÉ ") + nom + ("" if condition else f"   → {str(detail)[:300]}"))


def lire(*chemin):
    with open(os.path.join(SOURCE, *chemin), encoding="utf-8") as fichier:
        return fichier.read()


def bash(script, dossier):
    """Lance un petit script bash dans `dossier` (app-mac d'une copie) ; rend (code, sortie)."""
    resultat = subprocess.run(["bash", "-c", script], cwd=dossier, capture_output=True, text=True, timeout=60)
    return resultat.returncode, (resultat.stdout + resultat.stderr).strip()


# --- 1. Fiche de Sparkle ----------------------------------------------------------------------------
fiche = lire("dependances", "sparkle.txt")
valeurs = dict(re.findall(r"^(version|url|sha256)=(.+)$", fiche, re.MULTILINE))
verifier(re.fullmatch(r"\d+\.\d+\.\d+", valeurs.get("version", "")), "fiche : version figée", valeurs)
verifier(valeurs.get("url", "").startswith("https://github.com/sparkle-project/Sparkle/releases/download/")
         and f"/{valeurs.get('version')}/" in valeurs.get("url", ""),
         "fiche : archive officielle de CETTE version", valeurs.get("url"))
verifier(re.fullmatch(r"[0-9a-f]{64}", valeurs.get("sha256", "")), "fiche : empreinte SHA-256", valeurs)

# --- 2. Scripts : syntaxe ---------------------------------------------------------------------------
for script in ("maj/sparkle.sh", "maj/creer_cle.sh", "maj/verifier_en_ligne.sh", "construire_app.sh",
               "publier_app.sh"):
    code, sortie = bash(f"bash -n {script}", APP_MAC)
    verifier(code == 0, f"syntaxe : {script}", sortie)

# --- 3. Réglages communs ------------------------------------------------------------------------------
code, sortie = bash('source maj/sparkle.sh; printf "%s\\n%s\\n%s\\n" "$MAJ_FLUX" "$MAJ_PREFIXE" "$MAJ_DOSSIER_PUBLICATION"',
                    APP_MAC)
flux, prefixe, publication = (sortie.splitlines() + ["", "", ""])[:3]
verifier(code == 0 and flux == "https://iaover.fr/telechargements/maj/appcast-macos.xml",
         "flux : dans telechargements/maj/ du site", flux)
verifier(prefixe == "https://iaover.fr/telechargements/" and flux.startswith(prefixe + "maj/"),
         "DMG dans telechargements/ (comme ceux de la page Versions), flux dans son sous-dossier maj/", (flux, prefixe))
verifier(publication.startswith("build/"), "fichiers à publier rangés dans build/ (jamais sur GitHub)", publication)
gitignore = lire(".gitignore")
verifier("app-mac/build/" in gitignore and "*.dmg" in gitignore, ".gitignore : build/ et DMG exclus")

# --- 4. Clé publique ----------------------------------------------------------------------------------
copie = os.path.join(racine, "projet")
shutil.copytree(os.path.join(APP_MAC, "maj"), os.path.join(copie, "app-mac", "maj"))
os.makedirs(os.path.join(copie, "dependances"))
app_copie = os.path.join(copie, "app-mac")
cle_fichier = os.path.join(app_copie, "maj", "cle_publique.txt")
if os.path.exists(cle_fichier):
    os.remove(cle_fichier)
code, _ = bash("source maj/sparkle.sh; maj_lire_cle", app_copie)
verifier(code != 0, "clé : absente → refusée")
CLE = "pmK3qy0TqU0mPN3b7vZ1o0dQvQ7Lr3bJ8m2nVY1kq9E="
for contenu, attendu, nom in ((CLE + "\n", 0, "clé valide acceptée"),
                              ("  " + CLE + "\r\n", 0, "clé avec espaces et fin de ligne Windows acceptée"),
                              (CLE[:-2] + "=", 1, "clé trop courte refusée"),
                              ("<key>SUPublicEDKey</key>", 1, "texte quelconque refusé"),
                              ("", 1, "fichier vide refusé")):
    with open(cle_fichier, "w", encoding="utf-8") as fichier:
        fichier.write(contenu)
    code, sortie = bash('source maj/sparkle.sh; maj_lire_cle && printf "%s" "$MAJ_CLE_PUBLIQUE"', app_copie)
    verifier((code == 0) == (attendu == 0) and (attendu or sortie == CLE), f"clé : {nom}", (code, sortie))

# --- 5. Archive de Sparkle : mauvaise empreinte refusée, sans rien télécharger -------------------------
def ecrire_fiche(version, empreinte):
    with open(os.path.join(copie, "dependances", "sparkle.txt"), "w", encoding="utf-8") as fichier:
        fichier.write(f"version={version}\nurl=https://github.com/sparkle-project/Sparkle/releases/download/"
                      f"{version}/Sparkle-for-Swift-Package-Manager.zip\nsha256={empreinte}\n")


os.makedirs(os.path.join(app_copie, "build"), exist_ok=True)
archive = os.path.join(app_copie, "build", "sparkle-9.9.9.zip")
with open(archive, "wb") as fichier:
    fichier.write(b"pas une archive de Sparkle")
ecrire_fiche("9.9.9", "0" * 64)
code, sortie = bash("source maj/sparkle.sh; sparkle_preparer", app_copie)
verifier(code != 0 and "empreinte" in sortie and not os.path.exists(archive),
         "archive à la mauvaise empreinte : refusée et effacée", sortie)
ecrire_fiche("9.9.9", "pas-une-empreinte")
code, sortie = bash("source maj/sparkle.sh; sparkle_preparer", app_copie)
verifier(code != 0 and "mal rempli" in sortie, "fiche mal remplie : refusée avant tout téléchargement", sortie)
if shutil.which("ditto"):
    # sur un Mac : une archive juste est déballée (liens du cadre gardés) et reprise telle quelle
    faux = os.path.join(racine, "faux-sparkle")
    cadre = os.path.join(faux, "Sparkle.xcframework", "macos-arm64_x86_64", "Sparkle.framework")
    os.makedirs(os.path.join(cadre, "Versions", "B"))
    os.symlink("B", os.path.join(cadre, "Versions", "Current"))
    os.makedirs(os.path.join(faux, "bin"))
    for outil in ("generate_appcast", "generate_keys"):
        with open(os.path.join(faux, "bin", outil), "w") as fichier:
            fichier.write("#!/bin/sh\n")
        os.chmod(os.path.join(faux, "bin", outil), 0o755)
    with open(os.path.join(faux, "LICENSE"), "w") as fichier:
        fichier.write("MIT\n")
    subprocess.run(["ditto", "-c", "-k", faux, archive], check=True)
    ecrire_fiche("9.9.9", hashlib.sha256(open(archive, "rb").read()).hexdigest())
    code, sortie = bash('source maj/sparkle.sh; sparkle_preparer && printf "%s" "$SPARKLE_CADRE"', app_copie)
    verifier(code == 0 and os.path.islink(os.path.join(app_copie, sortie, "Versions", "Current")),
             "archive juste : déballée, liens du cadre gardés", sortie)

# --- 6. Info.plist de la version DMG -------------------------------------------------------------------
construire = lire("app-mac", "construire_app.sh")
bloc = re.search(r'CLES_MAJ="(.*?)"\nfi', construire, re.DOTALL)
bloc = bloc.group(1) if bloc else ""
for cle, nom in (("<key>SURequireSignedFeed</key><true/>", "flux signé exigé"),
                 ("<key>SUVerifyUpdateBeforeExtraction</key><true/>", "mise à jour vérifiée avant d'être ouverte"),
                 ("<key>SUEnableSystemProfiling</key><false/>", "aucun profil du Mac envoyé"),
                 ("<key>SUFeedURL</key><string>${MAJ_FLUX}</string>", "adresse du flux commune"),
                 ("<key>SUPublicEDKey</key><string>${MAJ_CLE_PUBLIQUE}</string>", "clé publique lue dans maj/")):
    verifier(cle in bloc, f"Info.plist : {nom}", bloc[:200])
verifier("SUEnableAutomaticChecks</key>" not in construire and "SUAutomaticallyUpdate</key>" not in construire,
         "Info.plist : rien de vérifié sans l'accord de l'utilisateur (question de Sparkle)")
verifier(re.search(r'case "\$IDENTITE" in "Developer ID Application:"\*\) MAJ=1', construire)
         and 'echec "Les mises à jour demandent un certificat Developer ID' in construire,
         "Sparkle seulement avec un certificat Developer ID")
version = re.search(r'^VERSION="([^"]+)"', construire, re.MULTILINE)
numero = re.search(r'^NUMERO="(\d+)"', construire, re.MULTILINE)
sys.path.insert(0, SOURCE)
import identite  # noqa: E402
verifier(version and version.group(1) == identite.VERSION, "version de l'app = version du moteur",
         (version and version.group(1), identite.VERSION))
verifier(numero is not None, "numéro de construction entier (comparé par Sparkle)")

# --- 7. Notes de version, publication ------------------------------------------------------------------
notes_chemin = os.path.join(APP_MAC, "maj", "notes", f"{identite.VERSION}.html")
notes = open(notes_chemin, encoding="utf-8").read() if os.path.isfile(notes_chemin) else ""
verifier(notes and not re.search(r"<!DOCTYPE|<html|<body", notes, re.IGNORECASE),
         "notes de version : présentes, simple morceau de HTML (rangées dans le flux)")
publier = lire("app-mac", "publier_app.sh")
verifier("--account \"$MAJ_COMPTE\"" in publier and "<!-- sparkle-signatures:" in publier
         and "--embed-release-notes" in publier and "--maximum-deltas 0" in publier,
         "publication : flux signé avec la clé du trousseau, signature vérifiée")
verifier(publier.count("source maj/sparkle.sh") == 1 and construire.count("source maj/sparkle.sh") == 1,
         "réglages communs lus par les deux scripts")

# --- 8. web.config du serveur --------------------------------------------------------------------------
try:
    config = ET.parse(os.path.join(APP_MAC, "maj", "web.config")).getroot()
    verifier(config.find("./system.webServer/directoryBrowse").get("enabled") == "false",
             "web.config : pas de liste du dossier")
    cache = config.find(f"./location[@path='{flux.rsplit('/', 1)[-1]}']/system.webServer/staticContent/clientCache")
    verifier(cache is not None and cache.get("cacheControlMode") == "DisableCache",
             "web.config : le flux (même nom que dans sparkle.sh) jamais gardé en cache")
except (ET.ParseError, OSError, AttributeError) as erreur:
    verifier(False, "web.config : XML valide", erreur)

# --- 9. Code Swift : Sparkle seulement s'il est là ------------------------------------------------------
dossier_swift = os.path.join(APP_MAC, "OVER")
non_gardes = []
for nom in sorted(os.listdir(dossier_swift)):
    if nom.endswith(".swift"):
        lignes = open(os.path.join(dossier_swift, nom), encoding="utf-8").read().splitlines()
        for i, ligne in enumerate(lignes):
            if ligne.strip() == "import Sparkle" and (i == 0 or lignes[i - 1].strip() != "#if canImport(Sparkle)"):
                non_gardes.append(nom)
verifier(not non_gardes, "Swift : « import Sparkle » toujours sous #if canImport(Sparkle)", non_gardes)
projet_xcode = lire("app-mac", "OVER.xcodeproj", "project.pbxproj")
verifier(len([l for l in projet_xcode.splitlines() if "MisesAJour.swift" in l]) == 4,
         "Xcode : MisesAJour.swift compilé (sans Sparkle)")
verifier("Sparkle" not in projet_xcode.replace("MisesAJour", ""),
         "Xcode (App Store, essais) : Sparkle jamais lié")

# --- 10. Emballage : tout le moteur va dans l'application -----------------------------------------------
emballer = lire("app-mac", "emballer.py")
liste = re.search(r"^SCRIPTS = \[(.*?)\]", emballer, re.MULTILINE | re.DOTALL)
exclus = re.search(r"^SCRIPTS_EXCLUS = \{(.*?)\}", emballer, re.MULTILINE)
emballes = set(re.findall(r'"([^"]+\.py)"', liste.group(1))) if liste else set()
exclus = set(re.findall(r'"([^"]+\.py)"', exclus.group(1))) if exclus else set()
scripts = {nom for nom in os.listdir(SOURCE) if nom.endswith(".py")}
verifier(scripts - exclus == emballes, "emballage : chaque script du moteur est rangé dans l'application",
         sorted((scripts - exclus) ^ emballes))

print(f"\n{len(reussis)} réussis, {len(rates)} ratés" + (f" : {rates}" if rates else ""))
shutil.rmtree(racine, True)
sys.exit(1 if rates else 0)
