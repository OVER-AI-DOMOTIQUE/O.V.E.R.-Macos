#!/bin/bash
# =============================================================================
#  Vérifie ce que iaover.fr donne VRAIMENT aux applications installées, après l'envoi des fichiers
#  de mise à jour (app-mac/build/maj) sur le site.
#  Usage : bash app-mac/maj/verifier_en_ligne.sh
#
#  - le flux (appcast-macos.xml) en ligne identique, à l'octet près, à celui fabriqué par publier_app.sh (il est signé :
#    un transfert FTP en mode « texte » qui change les fins de ligne casse la signature, et les
#    applications refuseraient alors toutes les mises à jour) ;
#  - chaque DMG annoncé trouvé à son adresse, avec la bonne taille et sans être pris pour une page web.
#  Ne change rien, ni ici ni sur le site.
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."     # app-mac
source maj/sparkle.sh

ok()    { printf '  \033[38;5;179m✓\033[0m %s\n' "$1"; }
echec() { printf '\n\033[38;5;197m✗ %s\033[0m\n\n' "$1" >&2; exit 1; }

FLUX_LOCAL="${MAJ_DOSSIER_PUBLICATION}/${MAJ_FICHIER_FLUX}"
[ -f "$FLUX_LOCAL" ] || echec "Pas de app-mac/${FLUX_LOCAL} : lance d'abord publier_app.sh."
TEMPORAIRE="$(mktemp -d "${TMPDIR:-/tmp}/over-maj.XXXXXX")"
trap 'rm -rf "$TEMPORAIRE"' EXIT

# 1. Le flux, sans passer par un cache
curl -fsSL -H 'Cache-Control: no-cache' -o "${TEMPORAIRE}/flux.xml" "$MAJ_FLUX" \
    || echec "Le site ne donne pas ${MAJ_FLUX} (dossier ou fichier absent, ou site arrêté)."
if ! cmp -s "${TEMPORAIRE}/flux.xml" "$FLUX_LOCAL"; then
    if [ "$(tr -d '\r' < "${TEMPORAIRE}/flux.xml" | shasum -a 256)" = "$(tr -d '\r' < "$FLUX_LOCAL" | shasum -a 256)" ]; then
        echec "${MAJ_FICHIER_FLUX} en ligne a des fins de ligne Windows : renvoie-le en mode BINAIRE (FileZilla ▸ Transfert ▸ Type de transfert ▸ Binaire)."
    fi
    echec "${MAJ_FICHIER_FLUX} en ligne n'est pas celui de app-mac/${FLUX_LOCAL} (ancien fichier, ou cache du serveur) : renvoie-le."
fi
ok "${MAJ_FICHIER_FLUX} en ligne identique (signature intacte)"

# 2. Les fichiers annoncés par le flux qui viennent de cette publication (les plus anciens ne sont
#    plus forcément dans build/maj : on vérifie seulement qu'ils sont toujours en ligne)
ADRESSES="$(grep -oE 'url="https://[^"]+"' "$FLUX_LOCAL" | sed 's/^url="//; s/"$//' | sort -u)"
[ -n "$ADRESSES" ] || echec "${MAJ_FICHIER_FLUX} n'annonce aucun fichier."
while IFS= read -r adresse; do
    nom="${adresse##*/}"
    entetes="$(curl -fsSIL "$adresse" 2>/dev/null | tr -d '\r')" \
        || echec "${nom} introuvable en ligne (${adresse})."
    # dernière réponse seulement (après d'éventuelles redirections)
    taille="$(printf '%s\n' "$entetes" | awk 'tolower($1)=="content-length:" {t=$2} END {print t}')"
    genre="$(printf '%s\n' "$entetes" | awk 'tolower($1)=="content-type:" {g=$2} END {print g}')"
    [[ "$genre" != text/html* ]] \
        || echec "${nom} est servi comme une page web (${genre}) : fichier absent à cette adresse, ou type .dmg inconnu du serveur."
    if [ -f "${MAJ_DOSSIER_PUBLICATION}/${nom}" ]; then
        attendue="$(stat -f %z "${MAJ_DOSSIER_PUBLICATION}/${nom}")"
        [ "$taille" = "$attendue" ] \
            || echec "${nom} en ligne fait ${taille:-?} octets au lieu de ${attendue} : envoi incomplet ? Renvoie-le (en binaire)."
        ok "${nom} en ligne, taille exacte ($(du -h "${MAJ_DOSSIER_PUBLICATION}/${nom}" | cut -f1))"
    else
        ok "${nom} toujours en ligne (version précédente)"
    fi
done <<< "$ADRESSES"

printf "\n\033[38;5;179mLes mises à jour sont en ligne.\033[0m Les copies d'O.V.E.R. qui vérifient toutes seules les verront\n"
printf 'dans la journée ; « Rechercher les mises à jour… » (menu O.V.E.R.) les montre tout de suite.\n\n'
