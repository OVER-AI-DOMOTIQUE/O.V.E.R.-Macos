// VueTaches.swift — ta liste de tâches, dans la colonne de gauche (onglet Tâches, ⌘T).
//
// Une ligne pour ajouter (« relancer le devis vendredi à 14h » : le moteur lit l'échéance dans la phrase),
// les tâches à faire (la plus proche d'abord, en rouge si en retard), puis celles qui sont faites.
// Clic sur le rond : coché ou décoché. Clic droit : reporter ou retirer. La liste vit dans taches.json,
// à côté de ton cerveau ; le moteur la renvoie après chaque changement (message « taches »).

import SwiftUI

struct VueTaches: View {
    @EnvironmentObject private var moteur: Moteur
    @State private var nouvelle = ""
    @State private var faitesOuvertes = false

    private var aFaire: [TacheOVER] { moteur.taches.filter { !$0.faite } }
    private var faites: [TacheOVER] { moteur.taches.filter { $0.faite } }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                TextField("Nouvelle tâche (ex. : appeler Marc demain 14h)", text: $nouvelle)
                    .textFieldStyle(.plain)
                    .onSubmit(ajouter)
                Button(action: ajouter) {
                    Image(systemName: "plus.circle.fill")
                        .foregroundColor(nouvelle.trimmingCharacters(in: .whitespaces).isEmpty ? .secondary : Palette.sarcelle)
                }
                .buttonStyle(.borderless)
                .disabled(nouvelle.trimmingCharacters(in: .whitespaces).isEmpty)
                .help("Ajouter la tâche (Entrée)")
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .textBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.secondary.opacity(0.25)))
            .padding(.horizontal, 10)
            .padding(.bottom, 8)
            .help("Écris la tâche, avec une date si tu veux (« vendredi », « demain à 9h », « le 12 »), puis Entrée")
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    if aFaire.isEmpty {
                        Text(faites.isEmpty ? "Rien à faire pour l'instant. Ajoute une tâche ci-dessus, ou dis-moi "
                                              + "« note que je dois… »."
                                            : "Tout est fait. Bravo !")
                            .font(.callout)
                            .foregroundColor(.secondary)
                            .padding(10)
                    }
                    ForEach(aFaire) { tache in
                        LigneTache(tache: tache)
                    }
                    if !faites.isEmpty {
                        Button {
                            faitesOuvertes.toggle()
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: faitesOuvertes ? "chevron.down" : "chevron.right")
                                    .font(.caption2)
                                Text("Faites (\(faites.count))")
                                    .font(.caption.weight(.semibold))
                            }
                            .foregroundColor(.secondary)
                            .padding(.horizontal, 8)
                            .padding(.top, 10)
                            .padding(.bottom, 2)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        if faitesOuvertes {
                            ForEach(faites) { tache in
                                LigneTache(tache: tache)
                            }
                        }
                    }
                }
                .padding(6)
            }
        }
    }

    private func ajouter() {
        moteur.ajouterTache(nouvelle)
        nouvelle = ""
    }
}

/// Une tâche : rond à cocher, texte, échéance ; menu contextuel pour reporter ou retirer.
struct LigneTache: View {
    @EnvironmentObject private var moteur: Moteur
    let tache: TacheOVER

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Button {
                moteur.cocherTache(tache.id, faite: !tache.faite)
            } label: {
                Image(systemName: tache.faite ? "checkmark.circle.fill" : "circle")
                    .foregroundColor(tache.faite ? Palette.sarcelle : (tache.enRetard ? Palette.rouge : .secondary))
                    .font(.body)
            }
            .buttonStyle(.borderless)
            .help(tache.faite ? "Décocher" : "Cocher : c'est fait")
            VStack(alignment: .leading, spacing: 2) {
                Text(tache.texte)
                    .font(.callout)
                    .strikethrough(tache.faite)
                    .foregroundColor(tache.faite ? .secondary : .primary)
                    .fixedSize(horizontal: false, vertical: true)
                if !tache.quand.isEmpty && !tache.faite {
                    Text(tache.enRetard ? "En retard · \(tache.quand)" : tache.quand)
                        .font(.caption)
                        .foregroundColor(tache.enRetard ? Palette.rouge : .secondary)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .contentShape(Rectangle())
        .contextMenu {
            if !tache.faite {
                Button("Reporter à demain") { moteur.reporterTache(tache.id, quand: "demain") }
                Button("Reporter à lundi") { moteur.reporterTache(tache.id, quand: "lundi") }
                Button("Reporter à la semaine prochaine") { moteur.reporterTache(tache.id, quand: "la semaine prochaine") }
                Button("Sans date") { moteur.reporterTache(tache.id, quand: "") }
                Divider()
            }
            Button("Retirer de la liste") { moteur.supprimerTache(tache.id) }
        }
    }
}
