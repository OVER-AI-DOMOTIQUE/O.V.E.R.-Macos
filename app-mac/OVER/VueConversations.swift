// VueConversations.swift — la colonne de gauche : tes conversations gardées (recherche, nouvelle) ou tes tâches
// (onglet Tâches, VueTaches.swift).
//
// La liste vient du moteur (message « conversations ») : la plus récente d'abord, celle qui est ouverte
// en surbrillance. Un clic l'ouvre ; clic droit : renommer, effacer (avec confirmation). La recherche
// cherche dans les titres et dans tous les messages, sans tenir compte des accents ni des majuscules.
// Rien ne change pendant qu'O.V.E.R. répond : la liste attend qu'il soit prêt.

import SwiftUI

struct VueConversations: View {
    @EnvironmentObject private var moteur: Moteur
    @State private var recherche = ""
    @State private var aRenommer: ResumeConversation?

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Picker("Afficher", selection: $moteur.ongletLateral) {
                    Text("Conversations").tag("conversations")
                    Text(titreTaches).tag("taches")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                if moteur.ongletLateral != "taches" {
                    Button(action: moteur.nouvelleConversation) {
                        Image(systemName: "square.and.pencil")
                    }
                    .buttonStyle(.borderless)
                    .disabled(!moteur.peutEnvoyer)
                    .help("Nouvelle conversation (⌘N)")
                }
            }
            .padding(.horizontal, 10)
            .padding(.top, 10)
            .padding(.bottom, 8)
            if moteur.ongletLateral == "taches" {
                VueTaches()
            } else {
                ChampRecherche(texte: $recherche)
                    .padding(.horizontal, 10)
                    .padding(.bottom, 8)
                    .onChange(of: recherche) { moteur.chercherConversations($0) }
                Divider()
                ScrollView {
                    // deux listes distinctes (recherche ou conversations) : chacune est reconstruite en entier quand
                    // on passe de l'une à l'autre (une seule pile qui change de contenu ne se redessinait pas toujours)
                    if enRecherche {
                        VStack(spacing: 2) { resultats }
                            .padding(6)
                            .id("recherche")
                    } else {
                        VStack(spacing: 2) {
                            ForEach(moteur.conversations) { conversation in
                                LigneConversation(conversation: conversation,
                                                  ouverte: conversation.id == moteur.conversationCourante,
                                                  renommer: { aRenommer = conversation })
                            }
                        }
                        .padding(6)
                        .id("liste")
                    }
                }
            }
        }
        .frame(maxHeight: .infinity)
        .background(Color(nsColor: .underPageBackgroundColor).opacity(0.5))
        .sheet(item: $aRenommer) { conversation in
            FeuilleRenommer(conversation: conversation) { titre in
                moteur.renommerConversation(conversation.id, titre: titre)
            }
        }
    }

    /// « Tâches (3) » : le nombre de tâches à faire.
    private var titreTaches: String {
        let nombre = moteur.taches.filter { !$0.faite }.count
        return nombre > 0 ? "Tâches (\(nombre))" : "Tâches"
    }

    private var enRecherche: Bool { !recherche.trimmingCharacters(in: .whitespaces).isEmpty }

    @ViewBuilder
    private var resultats: some View {
        if let resultats = moteur.resultatsRecherche {
            if resultats.isEmpty {
                Text("Aucune conversation ne parle de « \(recherche.trimmingCharacters(in: .whitespaces)) ».")
                    .font(.callout)
                    .foregroundColor(.secondary)
                    .padding(12)
            }
            ForEach(resultats) { resultat in
                Button {
                    moteur.ouvrirConversation(resultat.id)
                } label: {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(resultat.titre)
                            .font(.callout.weight(.medium))
                            .lineLimit(1)
                        Text(resultat.extrait)
                            .font(.caption)
                            .foregroundColor(.secondary)
                            .lineLimit(2)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 6)
                        .fill(resultat.id == moteur.conversationCourante ? Palette.sarcelle.opacity(0.18) : .clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!moteur.peutEnvoyer)
            }
        } else {
            ProgressView()
                .controlSize(.small)
                .padding(12)
        }
    }
}

/// Une ligne de la liste : titre, date, nombre d'échanges ; menu contextuel pour renommer ou effacer.
struct LigneConversation: View {
    @EnvironmentObject private var moteur: Moteur
    let conversation: ResumeConversation
    let ouverte: Bool
    let renommer: () -> Void

    var body: some View {
        Button {
            moteur.ouvrirConversation(conversation.id)
        } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(conversation.titre)
                    .font(.callout.weight(ouverte ? .semibold : .regular))
                    .lineLimit(1)
                Text(detail)
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: 6).fill(ouverte ? Palette.sarcelle.opacity(0.18) : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!moteur.peutEnvoyer && !ouverte)
        .contextMenu {
            Button("Renommer…", action: renommer)
                .disabled(!moteur.peutEnvoyer || conversation.echanges == 0)
            Button("Effacer…") { moteur.conversationASupprimer = conversation }
                .disabled(!moteur.peutEnvoyer)
        }
        .help(conversation.titre)
    }

    private var detail: String {
        if conversation.echanges == 0 { return "Vide" }
        let echanges = conversation.echanges == 1 ? "1 échange" : "\(conversation.echanges) échanges"
        let date = dateCourte(conversation.modifieeLe)
        return date.isEmpty ? echanges : "\(date)  ·  \(echanges)"
    }
}

/// Champ de recherche discret, avec une croix pour vider.
struct ChampRecherche: View {
    @Binding var texte: String

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass")
                .foregroundColor(.secondary)
            TextField("Rechercher", text: $texte)
                .textFieldStyle(.plain)
            if !texte.isEmpty {
                Button {
                    texte = ""
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundColor(.secondary)
                }
                .buttonStyle(.borderless)
                .help("Effacer la recherche")
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .textBackgroundColor)))
        .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.secondary.opacity(0.25)))
    }
}

/// Feuille « Renommer la conversation ».
struct FeuilleRenommer: View {
    let conversation: ResumeConversation
    let valider: (String) -> Void
    @State private var titre = ""
    @Environment(\.dismiss) private var fermer

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Renommer la conversation")
                .font(.headline)
            TextField("Titre", text: $titre)
                .textFieldStyle(.roundedBorder)
                .frame(width: 320)
                .onSubmit(enregistrer)
            HStack {
                Spacer()
                Button("Annuler") { fermer() }
                    .keyboardShortcut(.cancelAction)
                Button("Renommer", action: enregistrer)
                    .keyboardShortcut(.defaultAction)
                    .disabled(titre.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(20)
        .onAppear { titre = conversation.titre }
    }

    private func enregistrer() {
        let propre = titre.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !propre.isEmpty else { return }
        valider(propre)
        fermer()
    }
}
