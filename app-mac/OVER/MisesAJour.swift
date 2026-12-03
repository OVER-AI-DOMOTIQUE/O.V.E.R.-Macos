// MisesAJour.swift — mises à jour de l'application hors App Store (Sparkle, flux sur iaover.fr).
//
// Seulement dans la version distribuée en DMG : construire_app.sh y ajoute Sparkle avec un certificat
// Developer ID (adresse du flux et clé publique dans Info.plist, voir app-mac/maj/sparkle.sh).
// La version App Store est mise à jour par l'App Store, et celle d'Xcode (essais) n'a pas Sparkle :
// tout est alors inactif (`disponible` faux) et rien n'est affiché.
//
// Avec l'accord de l'utilisateur : Sparkle demande au 2e lancement s'il peut vérifier tout seul (une
// fois par jour) ; le réglage est ensuite dans Paramètres ▸ Démarrage, et « Rechercher les mises à
// jour… » (menu O.V.E.R.) vérifie à la demande. Ce qui part : une simple demande du fichier des
// versions (https://iaover.fr/telechargements/maj/appcast-macos.xml), avec le numéro de version d'O.V.E.R. ; ni profil du Mac, ni conversation.
// Sécurité : le flux et chaque mise à jour sont signés (clé EdDSA de l'auteur) et vérifiés avant même
// d'être ouverts ; l'application téléchargée doit en plus porter la même signature Apple.
//
// Réglages gardés par Sparkle lui-même (préférences de l'application), pas par le moteur Python.

import AppKit
import Combine
#if canImport(Sparkle)
import Sparkle
#endif

final class MisesAJour: NSObject, ObservableObject {
    static let partage = MisesAJour()

    /// Sparkle présent et démarré (version DMG correctement construite)
    @Published private(set) var disponible = false
    /// Une vérification peut être lancée maintenant (aucune n'est en cours)
    @Published private(set) var peutVerifier = false
    /// Version trouvée par une vérification automatique, pas encore montrée : rappel discret dans
    /// l'en-tête et dans le menu de la barre des menus, plutôt qu'une fenêtre qui surgit
    @Published private(set) var versionEnAttente: String?

    #if canImport(Sparkle)
    private var controleur: SPUStandardUpdaterController?
    private var observations: [NSKeyValueObservation] = []
    #endif

    /// Vérifier tout seul, une fois par jour
    var verificationAutomatique: Bool {
        get {
            #if canImport(Sparkle)
            return controleur?.updater.automaticallyChecksForUpdates ?? false
            #else
            return false
            #endif
        }
        set {
            #if canImport(Sparkle)
            controleur?.updater.automaticallyChecksForUpdates = newValue
            #endif
        }
    }

    /// Télécharger tout seul et installer à la fermeture d'O.V.E.R. (si la vérification automatique est active)
    var installationAutomatique: Bool {
        get {
            #if canImport(Sparkle)
            return controleur?.updater.automaticallyDownloadsUpdates ?? false
            #else
            return false
            #endif
        }
        set {
            #if canImport(Sparkle)
            controleur?.updater.automaticallyDownloadsUpdates = newValue
            #endif
        }
    }

    /// Dernière vérification faite (automatique ou demandée)
    var derniereVerification: Date? {
        #if canImport(Sparkle)
        return controleur?.updater.lastUpdateCheckDate
        #else
        return nil
        #endif
    }

    /// Version installée, telle qu'affichée (« 0.2 »)
    var versionInstallee: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
    }

    /// Au lancement de l'application. Sans Sparkle ou sans flux et clé dans Info.plist : ne fait rien.
    func demarrer() {
        #if canImport(Sparkle)
        guard controleur == nil,
              let flux = Bundle.main.object(forInfoDictionaryKey: "SUFeedURL") as? String, !flux.isEmpty,
              let cle = Bundle.main.object(forInfoDictionaryKey: "SUPublicEDKey") as? String, !cle.isEmpty
        else { return }
        let nouveau = SPUStandardUpdaterController(startingUpdater: false, updaterDelegate: self,
                                                   userDriverDelegate: self)
        do {
            try nouveau.updater.start()
        } catch {
            // configuration refusée par Sparkle : pas de mises à jour, mais l'application marche
            NSLog("O.V.E.R. : mises à jour désactivées (%@)", error.localizedDescription)
            return
        }
        controleur = nouveau
        disponible = true
        let updater = nouveau.updater
        observations = [
            updater.observe(\.canCheckForUpdates, options: [.initial, .new]) { [weak self] _, changement in
                let possible = changement.newValue ?? false
                DispatchQueue.main.async { self?.peutVerifier = possible }
            },
            // réglages changés ailleurs (question de Sparkle au 2e lancement, case de sa fenêtre)
            updater.observe(\.automaticallyChecksForUpdates, options: [.new]) { [weak self] _, _ in
                DispatchQueue.main.async { self?.objectWillChange.send() }
            },
            updater.observe(\.automaticallyDownloadsUpdates, options: [.new]) { [weak self] _, _ in
                DispatchQueue.main.async { self?.objectWillChange.send() }
            },
        ]
        #endif
    }

    /// « Rechercher les mises à jour… » : montre la fenêtre de Sparkle (aussi pour une version en attente).
    func verifierMaintenant() {
        #if canImport(Sparkle)
        guard let controleur = controleur else { return }
        // l'application peut être en arrière-plan (fenêtre fermée) : la fenêtre de Sparkle doit passer devant
        NSApp.activate(ignoringOtherApps: true)
        controleur.checkForUpdates(nil)
        #endif
    }
}

#if canImport(Sparkle)
extension MisesAJour: SPUUpdaterDelegate, SPUStandardUserDriverDelegate {
    // Rappels discrets (« gentle reminders ») : une mise à jour trouvée toute seule pendant que
    // l'utilisateur fait autre chose ne fait pas surgir de fenêtre ; un bouton l'attend dans l'en-tête.
    var supportsGentleScheduledUpdateReminders: Bool { true }

    func standardUserDriverShouldHandleShowingScheduledUpdate(_ update: SUAppcastItem,
                                                              andInImmediateFocus immediateFocus: Bool) -> Bool {
        // juste après le lancement (ou après une longue pause), Sparkle peut la montrer tout de suite
        immediateFocus
    }

    func standardUserDriverWillHandleShowingUpdate(_ handleShowingUpdate: Bool, forUpdate update: SUAppcastItem,
                                                   state: SPUUserUpdateState) {
        guard !handleShowingUpdate else { return }
        let version = update.displayVersionString
        DispatchQueue.main.async { self.versionEnAttente = version }
    }

    func standardUserDriverDidReceiveUserAttention(forUpdate update: SUAppcastItem) {
        DispatchQueue.main.async { self.versionEnAttente = nil }
    }

    func standardUserDriverWillFinishUpdateSession() {
        DispatchQueue.main.async { self.versionEnAttente = nil }
    }
}
#endif
