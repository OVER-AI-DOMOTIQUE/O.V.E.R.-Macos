#!/bin/bash
# =============================================================================
#  Mises à jour hors App Store (Sparkle) : réglages communs et préparation de Sparkle.
#  Lu (« source ») par construire_app.sh, publier_app.sh et maj/creer_cle.sh, depuis app-mac/.
#
#  Sur le site : les DMG dans le dossier des téléchargements, comme ceux de la page Versions
#  (https://iaover.fr/telechargements/OVER-0.2.dmg), et le flux dans son sous-dossier maj/.
#  Le flux (appcast-macos.xml, « -macos » pour laisser la place aux futures versions Windows et Linux)
#  est la liste signée des versions publiées : numéro, DMG, taille, signature, nouveautés. Son adresse
#  est écrite DANS chaque application publiée : une fois la 0.2 distribuée, elle ne doit plus changer
#  (sinon les copies déjà installées ne trouveraient plus les mises à jour).
# =============================================================================

MAJ_FLUX="https://iaover.fr/telechargements/maj/appcast-macos.xml"
MAJ_FICHIER_FLUX="${MAJ_FLUX##*/}"            # appcast-macos.xml (generate_appcast prend ce nom)
MAJ_PREFIXE="https://iaover.fr/telechargements/"   # où sont les DMG (ceux de la page Versions)
MAJ_SITE="https://iaover.fr/Versions.aspx"    # la page Versions, lien du flux
MAJ_COMPTE="over"                             # nom de la clé privée dans le trousseau (generate_keys --account)
MAJ_CLE_FICHIER="maj/cle_publique.txt"        # clé PUBLIQUE (sans secret) : écrite par maj/creer_cle.sh
MAJ_DOSSIER_PUBLICATION="build/maj"           # DMG et flux prêts à envoyer sur le site

# Prépare Sparkle dans build/ (téléchargé une fois, empreinte SHA-256 vérifiée à chaque fois).
# Définit SPARKLE_VERSION, SPARKLE_CADRE (Sparkle.framework), SPARKLE_OUTILS (generate_keys…),
# SPARKLE_LICENCE. Renvoie 1 avec un message sur la sortie d'erreur si quelque chose ne va pas.
sparkle_preparer() {
    local fiche="../dependances/sparkle.txt" url empreinte archive dossier temporaire calculee
    [ -f "$fiche" ] || { echo "Fiche de Sparkle absente : dependances/sparkle.txt." >&2; return 1; }
    SPARKLE_VERSION="$(sed -n 's/^version=//p' "$fiche")"
    url="$(sed -n 's/^url=//p' "$fiche")"
    empreinte="$(sed -n 's/^sha256=//p' "$fiche")"
    [[ "$SPARKLE_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$url" == https://github.com/sparkle-project/* \
       && "$empreinte" =~ ^[0-9a-f]{64}$ ]] || { echo "dependances/sparkle.txt est mal rempli." >&2; return 1; }
    dossier="build/sparkle-${SPARKLE_VERSION}"
    archive="build/sparkle-${SPARKLE_VERSION}.zip"
    SPARKLE_CADRE="${dossier}/Sparkle.xcframework/macos-arm64_x86_64/Sparkle.framework"
    SPARKLE_OUTILS="${dossier}/bin"
    SPARKLE_LICENCE="${dossier}/LICENSE"
    mkdir -p build
    # L'archive est gardée : on revérifie son empreinte, puis on la redéballe si besoin.
    if [ ! -f "$archive" ]; then
        temporaire="${archive}.partiel"
        curl -fsSL --retry 2 -o "$temporaire" "$url" \
            || { rm -f "$temporaire"; echo "Téléchargement de Sparkle impossible (connexion Internet ?)." >&2; return 1; }
        mv "$temporaire" "$archive"
    fi
    calculee="$(shasum -a 256 "$archive" | cut -d' ' -f1)"
    if [ "$calculee" != "$empreinte" ]; then
        rm -f "$archive"
        echo "L'archive de Sparkle n'a pas l'empreinte attendue : effacée, rien n'a été utilisé." >&2
        return 1
    fi
    if [ ! -f "${dossier}/.verifie-${empreinte}" ] || [ ! -d "$SPARKLE_CADRE" ]; then
        rm -rf "$dossier"
        mkdir -p "$dossier"
        # ditto garde les liens symboliques du cadre (Versions/Current…)
        ditto -x -k "$archive" "$dossier" || { echo "Impossible de déballer Sparkle." >&2; return 1; }
        touch "${dossier}/.verifie-${empreinte}"
    fi
    [ -d "$SPARKLE_CADRE" ] && [ -x "${SPARKLE_OUTILS}/generate_appcast" ] && [ -f "$SPARKLE_LICENCE" ] \
        || { echo "Archive de Sparkle incomplète (${dossier})." >&2; return 1; }
}

# Lit la clé publique (maj/cle_publique.txt) dans MAJ_CLE_PUBLIQUE. Renvoie 1 si absente ou invalide.
maj_lire_cle() {
    MAJ_CLE_PUBLIQUE=""
    [ -f "$MAJ_CLE_FICHIER" ] || return 1
    MAJ_CLE_PUBLIQUE="$(tr -d ' \r\n' < "$MAJ_CLE_FICHIER")"
    # clé Ed25519 : 32 octets, soit 44 caractères en base64
    [[ "$MAJ_CLE_PUBLIQUE" =~ ^[A-Za-z0-9+/]{43}=$ ]]
}
