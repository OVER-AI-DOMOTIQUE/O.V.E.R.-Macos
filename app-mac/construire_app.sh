#!/bin/bash
# =============================================================================
#  Construit l'application O.V.E.R. pour Mac SANS Xcode, hors App Store (sans bac à sable).
#  Utilise les outils de développement Apple déjà installés (swiftc, iconutil).
#  Usage : bash construire_app.sh
#  Résultat : OVER.app rangée à côté des scripts d'O.V.E.R. (dossier parent de app-mac).
#   - après « bash emballer.sh » : Python et les scripts sont DANS l'application, qui marche seule
#     (tes données : ~/Library/Application Support/O.V.E.R.) ; tu peux la ranger dans Applications ;
#   - sinon : elle se sert du dossier O.V.E.R. (scripts, .venv, modèle) ; garde-la à côté des scripts.
#
#  Avec Xcode : Product ▸ Build For ▸ Profiling (⇧⌘I) compile la version Release et la range
#  aussi à côté des scripts ; ⌘R (version Debug, pour les essais) la laisse dans Xcode.
#  Signature : locale (« ad hoc »), avec le Hardened Runtime et seulement les droits du fichier
#  OVER/OVER-HorsAppStore.entitlements (micro, rappels et agenda). Pour distribuer hors App Store :
#  bash publier_app.sh. Pour l'App Store : Xcode ▸ Product ▸ Archive (voir README).
#  Variables (pour publier_app.sh) : IDENTITE (certificat, « - » par défaut), RANGER=0 (ne pas copier
#  l'application à côté des scripts), MAJ=0/1 (avec ou sans les mises à jour Sparkle, voir plus bas).
#
#  Mises à jour (Sparkle, flux sur iaover.fr, réglages dans maj/sparkle.sh) : ajoutées d'office avec un
#  certificat « Developer ID Application » (la version distribuée en DMG), jamais avec la signature
#  locale « - » (macOS refuserait de charger Sparkle signé localement dans une app au Hardened Runtime).
#  Il faut d'abord la clé : bash app-mac/maj/creer_cle.sh (une seule fois). MAJ=0 : sans Sparkle.
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

VERSION="0.2"
NUMERO="2"                              # numéro de construction : +1 à chaque version publiée (mises à jour)
CIBLE="$(uname -m)-apple-macos12.0"
APP="build/OVER.app"
ICONES="OVER/Assets.xcassets/AppIcon.appiconset"
LOGO="OVER/Assets.xcassets/Logo.imageset"
DOSSIER_OVER="$(cd .. && pwd)"          # le dossier des scripts (serveur.py, .venv, modeles)
DESTINATION="${DOSSIER_OVER}/OVER.app"
IDENTITE="${IDENTITE:--}"
RANGER="${RANGER:-1}"
MAJ="${MAJ:-auto}"

etape() { printf '\n\033[38;5;37m▸ %s\033[0m\n' "$1"; }
ok()    { printf '  \033[38;5;179m✓\033[0m %s\n' "$1"; }
echec() { printf '\n\033[38;5;197m✗ %s\033[0m\n\n' "$1" >&2; exit 1; }

command -v xcrun >/dev/null 2>&1 || echec "Outils de développement Apple absents : lance « xcode-select --install »."
SDK="$(xcrun --sdk macosx --show-sdk-path 2>/dev/null)" || echec "Kit de développement macOS introuvable."

# Mises à jour : avec Sparkle seulement pour la version distribuée (Developer ID)
source maj/sparkle.sh
case "$MAJ" in
    auto) case "$IDENTITE" in "Developer ID Application:"*) MAJ=1 ;; *) MAJ=0 ;; esac ;;
    0|1) ;;
    *) echec "MAJ : 0 (sans mises à jour) ou 1 (avec)." ;;
esac
OPTIONS_MAJ=()
CLES_MAJ=""
if [ "$MAJ" = "1" ]; then
    [ "$IDENTITE" != "-" ] || echec "Les mises à jour demandent un certificat Developer ID (IDENTITE=…), pas la signature locale."
    maj_lire_cle || echec "Clé des mises à jour absente (app-mac/${MAJ_CLE_FICHIER}) : lance d'abord « bash app-mac/maj/creer_cle.sh »."
    sparkle_preparer || echec "Sparkle n'a pas pu être préparé (message ci-dessus)."
    # Sparkle est lié au programme et cherché dans Contents/Frameworks
    OPTIONS_MAJ=(-F "$(dirname "$SPARKLE_CADRE")" -framework Sparkle
                 -Xlinker -rpath -Xlinker @executable_path/../Frameworks)
    # SURequireSignedFeed + SUVerifyUpdateBeforeExtraction : le flux ET chaque mise à jour doivent être
    # signés par la clé privée, vérifiés avant même d'être ouverts. SUEnableAutomaticChecks absent :
    # Sparkle demande au 2e lancement s'il peut vérifier tout seul (réglage ensuite dans Paramètres).
    CLES_MAJ="    <key>SUFeedURL</key><string>${MAJ_FLUX}</string>
    <key>SUPublicEDKey</key><string>${MAJ_CLE_PUBLIQUE}</string>
    <key>SURequireSignedFeed</key><true/>
    <key>SUVerifyUpdateBeforeExtraction</key><true/>
    <key>SUEnableSystemProfiling</key><false/>
    <key>SUScheduledCheckInterval</key><integer>86400</integer>"
fi

etape "1/5  Nettoyage"
rm -rf "build/OVER.app" "build/AppIcon.iconset"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "build/AppIcon.iconset"
ok "build/ prêt"

etape "2/5  Compilation (Swift, macOS 12 ou plus récent)"
# chemins complets : l'application s'en sert pour retrouver le dossier d'O.V.E.R.
xcrun swiftc -O -parse-as-library -sdk "$SDK" -target "$CIBLE" ${OPTIONS_MAJ[@]+"${OPTIONS_MAJ[@]}"} \
    "$(pwd)"/OVER/*.swift -o "$APP/Contents/MacOS/OVER" \
    || echec "La compilation a échoué. Copie les lignes « error: » ci-dessus et envoie-les-moi."
if [ "$MAJ" = "1" ]; then
    ok "programme compilé pour $(uname -m), avec les mises à jour (Sparkle ${SPARKLE_VERSION})"
else
    ok "programme compilé pour $(uname -m) (sans mises à jour automatiques)"
fi

etape "3/5  Icône et fiche de l'application"
cp "$ICONES"/icon_*.png "build/AppIcon.iconset/"
cp "$LOGO"/Logo.png "$LOGO"/Logo@2x.png "$APP/Contents/Resources/"
cp OVER/Assets.xcassets/IconeApplication.imageset/IconeApplication*.png "$APP/Contents/Resources/"
cp OVER/Assets.xcassets/IconeBarreMenus.imageset/IconeBarreMenus*.png "$APP/Contents/Resources/"
iconutil -c icns "build/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key><string>fr</string>
    <key>CFBundleDisplayName</key><string>O.V.E.R.</string>
    <key>CFBundleExecutable</key><string>OVER</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>CFBundleIdentifier</key><string>fr.iaover.over</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundleName</key><string>OVER</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>${VERSION}</string>
    <key>CFBundleVersion</key><string>${NUMERO}</string>
    <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
    <key>LSMinimumSystemVersion</key><string>12.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSHumanReadableCopyright</key><string>© 2026 Jessy · iaover.fr</string>
    <key>NSPrincipalClass</key><string>NSApplication</string>
    <key>NSMicrophoneUsageDescription</key><string>O.V.E.R. t'écoute quand tu appuies sur le bouton micro. Ta voix est transformée en texte sur ton Mac : rien n'est envoyé.</string>
    <key>NSRemindersUsageDescription</key><string>O.V.E.R. crée les rappels que tu lui demandes et lit ceux du jour pour ton briefing. Rien ne quitte ton Mac.</string>
    <key>NSRemindersFullAccessUsageDescription</key><string>O.V.E.R. crée les rappels que tu lui demandes et lit ceux du jour pour ton briefing. Rien ne quitte ton Mac.</string>
    <key>NSCalendarsUsageDescription</key><string>O.V.E.R. lit tes rendez-vous du jour pour ton briefing. Rien ne quitte ton Mac.</string>
    <key>NSCalendarsFullAccessUsageDescription</key><string>O.V.E.R. lit tes rendez-vous du jour pour ton briefing. Rien ne quitte ton Mac.</string>
    <key>ITSAppUsesNonExemptEncryption</key><false/>
${CLES_MAJ}
</dict>
</plist>
PLIST
ok "icône et Info.plist en place"
if [ "$MAJ" = "1" ]; then
    # Le cadre Sparkle, sans ses services XPC (utiles seulement aux apps en bac à sable)
    mkdir -p "$APP/Contents/Frameworks"
    ditto "$SPARKLE_CADRE" "$APP/Contents/Frameworks/Sparkle.framework"
    rm -rf "$APP/Contents/Frameworks/Sparkle.framework/Versions/B/XPCServices" \
           "$APP/Contents/Frameworks/Sparkle.framework/XPCServices"
    ok "Sparkle ${SPARKLE_VERSION} rangé dans l'application (flux : ${MAJ_FLUX})"
fi

etape "4/5  Python et les scripts dans l'application"
if [ -f build/Ressources/emballage.json ]; then
    bash embarquer.sh "$APP" "$IDENTITE" direct || echec "Impossible de ranger Python dans l'application."
    ok "application autonome : $(du -sh "$APP" | cut -f1)"
else
    echo "  Pas d'emballage (bash app-mac/emballer.sh) : l'application se servira du dossier O.V.E.R."
fi
if [ "$MAJ" = "1" ]; then
    # Licence de Sparkle, avec celles des autres composants (après embarquer.sh, qui refait ce dossier)
    LICENCES="$APP/Contents/Resources/licences"
    mkdir -p "$LICENCES"
    cp "$SPARKLE_LICENCE" "$LICENCES/Sparkle-${SPARKLE_VERSION}.txt"
    if [ -f "$LICENCES/LISEZMOI.txt" ]; then
        chmod u+w "$LICENCES/LISEZMOI.txt"
        printf '%s\n' "- Sparkle ${SPARKLE_VERSION} (MIT, avec des parties BSD et zlib : Sparkle-${SPARKLE_VERSION}.txt) —" \
            "  mises à jour de l'application — https://sparkle-project.org" >> "$LICENCES/LISEZMOI.txt"
    fi
    ok "licence de Sparkle rangée avec les autres"
fi

etape "5/5  Signature"
if [ "$IDENTITE" = "-" ]; then HORODATAGE="--timestamp=none"; else HORODATAGE="--timestamp"; fi
if [ "$MAJ" = "1" ]; then
    # de l'intérieur vers l'extérieur : les programmes de Sparkle, puis le cadre (méthode de Sparkle)
    CADRE="$APP/Contents/Frameworks/Sparkle.framework"
    for partie in "$CADRE/Versions/B/Autoupdate" "$CADRE/Versions/B/Updater.app" "$CADRE"; do
        codesign --force "$HORODATAGE" --sign "$IDENTITE" --options runtime "$partie" \
            || echec "Impossible de signer ${partie#"$APP/"}."
    done
fi
codesign --force "$HORODATAGE" --sign "$IDENTITE" --options runtime --entitlements OVER/OVER-HorsAppStore.entitlements "$APP" \
    || echec "La signature a échoué."
codesign --verify --deep --strict "$APP" || echec "La signature ne se vérifie pas."
ok "signée ($IDENTITE)"
if [ "$RANGER" = "1" ]; then
    rm -rf "$DESTINATION"
    ditto "$APP" "$DESTINATION"
    ok "rangée dans ${DOSSIER_OVER}"
    printf '\n\033[38;5;179mOVER.app est prête :\033[0m  %s\n' "$DESTINATION"
    printf 'Lance-la :  open "%s"   (ou double-clic dans le Finder)\n\n' "$DESTINATION"
fi
