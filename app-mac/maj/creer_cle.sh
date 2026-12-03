#!/bin/bash
# =============================================================================
#  Crée, UNE SEULE FOIS, la clé qui signe les mises à jour d'O.V.E.R. (hors App Store).
#  Usage : bash app-mac/maj/creer_cle.sh
#
#  - la clé PRIVÉE reste dans ton trousseau (session) : elle signe chaque DMG et le flux appcast-macos.xml
#    au moment de publier (publier_app.sh) ; elle ne quitte jamais ton Mac ;
#  - la clé PUBLIQUE est écrite dans app-mac/maj/cle_publique.txt : elle va dans chaque application,
#    qui refuse toute mise à jour qui n'est pas signée par ta clé privée. Elle n'a rien de secret.
#  Relancé alors que la clé existe déjà : rien n'est recréé, la clé publique est simplement réécrite.
#
#  IMPORTANT : sans cette clé privée, plus aucune mise à jour ne pourra être installée par les
#  copies d'O.V.E.R. déjà distribuées. Fais-en une sauvegarde (voir à la fin du script).
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."     # app-mac
source maj/sparkle.sh

ok()    { printf '  \033[38;5;179m✓\033[0m %s\n' "$1"; }
echec() { printf '\n\033[38;5;197m✗ %s\033[0m\n\n' "$1" >&2; exit 1; }

sparkle_preparer || echec "Sparkle n'a pas pu être préparé (message ci-dessus)."
ok "Sparkle ${SPARKLE_VERSION} prêt"

printf '\nmacOS va peut-être demander l’accès au trousseau : choisis « Toujours autoriser ».\n\n'
"${SPARKLE_OUTILS}/generate_keys" --account "$MAJ_COMPTE" >/dev/null \
    || echec "generate_keys a échoué (accès au trousseau refusé ?)."
CLE="$("${SPARKLE_OUTILS}/generate_keys" --account "$MAJ_COMPTE" -p)" \
    || echec "Impossible de lire la clé publique dans le trousseau."
printf '%s\n' "$CLE" > "$MAJ_CLE_FICHIER"
maj_lire_cle || echec "La clé publique lue n'a pas la bonne forme : « $CLE »."
ok "clé publique écrite dans app-mac/${MAJ_CLE_FICHIER} : ${MAJ_CLE_PUBLIQUE}"

cat <<FIN

Sauvegarde de la clé privée (à faire une fois, puis à garder hors de ce Mac et hors de GitHub) :

    "$(pwd)/${SPARKLE_OUTILS}/generate_keys" --account ${MAJ_COMPTE} -x ~/Desktop/cle-mises-a-jour-OVER.txt

  Range ce fichier dans un endroit sûr (clé USB rangée, gestionnaire de mots de passe), puis
  supprime-le du Bureau. Sur un autre Mac, il se réimporte avec la même commande et « -f » à la
  place de « -x ». Quiconque a ce fichier peut signer une fausse mise à jour : ne l'envoie à personne.
FIN
