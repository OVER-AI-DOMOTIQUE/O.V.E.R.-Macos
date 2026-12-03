# -*- coding: utf-8 -*-
"""
Noyau d'O.V.E.R. — le cerveau du programme, sans affichage.

Il charge le modèle, tient les conversations (gardées d'un lancement à l'autre, conversations.py),
lance les recherches web et les actions sur le Mac, gère le cerveau, les paramètres, la voix,
le briefing et les commandes. Il ne parle jamais directement à l'écran : il passe
par une « interface », fournie soit par le Terminal (over_chat.py), soit par
l'application Mac (serveur.py). Les deux se comportent donc exactement pareil.
"""

import contextlib
import ctypes
import datetime
import json
import os
import re
import tempfile
import threading
import time

import llama_cpp
from llama_cpp import Llama

import actions
import briefing
import conversations as module_conversations
import documents as module_documents
import identite
import memoire_modele
import plateforme
import taches as module_taches
import reglages
import web
from balises import MOTIF_BALISE, FiltreBalises, nettoyer_contenu
from cerveau import (LIBELLES, QUESTIONS, Cerveau, fait_vient_de_l_utilisateur, forme_nom, interpreter_confirmation,
                     nettoyer_fait, questionnaire, trouver_champ)
from parametres import Parametres, cle_depuis_nom
import demarrage
import ecoute as module_ecoute
import voix as module_voix
from voix import Voix


# --- Interface ----------------------------------------------------------------------

class Interface:
    """Ce que le noyau attend de l'interface. Chaque interface (Terminal, application) la complète."""

    nom = plateforme.INTERFACE_TERMINAL   # où O.V.E.R. tourne, pour son identité
    astuces_clavier = True            # afficher les raccourcis clavier (inutile avec des boutons)

    def dire(self, texte):
        """Phrase d'O.V.E.R. écrite d'avance (sans passer par le modèle)."""

    def info(self, texte):
        """Renseignement discret (mémoire pleine, conversation effacée…)."""

    def erreur(self, texte):
        """Problème à signaler."""

    def demander(self, question, valeur_actuelle="", choix=None, aide="", extrait=""):
        """Pose une question et renvoie la réponse (texte), ou None si l'utilisateur arrête.
        choix : [(libellé, valeur)] proposés en boutons (valeur None = arrêter).
        extrait : passage à mettre en valeur (l'information à retenir)."""
        return None

    def texte(self, morceau):
        """Morceau visible de la réponse du modèle, au fil de l'eau."""

    def fin_passage(self):
        """Le modèle a fini d'écrire (une réponse peut avoir deux passages : avant et après une recherche)."""

    def fin_reponse(self, sources, statistiques):
        """Réponse complète : sources consultées et chiffres de vitesse."""

    def recherche_debut(self, requete):
        """Une recherche web commence."""

    def recherche_fin(self, recherche):
        """Recherche terminée (recherche = None si elle a été annulée)."""

    def afficher_cerveau(self, fiche):
        """Contenu du cerveau : {"vide", "lignes": [(libellé, valeur)], "souvenirs", "taille", "limite", "chemin"}."""

    def afficher_aide(self, lignes):
        """Liste des commandes."""

    def alerte(self, texte):
        """Évènement qui arrive tout seul, plus tard (fin d'un minuteur). Peut venir d'un autre fil."""

    def preparation(self, en_cours):
        """Le modèle lit sa consigne en arrière-plan (True), puis a fini (False). Peut venir d'un autre fil."""

    def historique(self, messages):
        """Conversation reprise au démarrage : [(« utilisateur » ou « over », texte affiché)]."""

    def conversations(self, liste, courante):
        """Liste des conversations gardées (la plus récente d'abord) : [{id, titre, modifiee_le, echanges,
        courante}] et l'identifiant de celle qui est ouverte."""

    def conversation_ouverte(self, ident, titre, messages):
        """Une autre conversation est ouverte (ou une nouvelle, vide) : l'écran montre ses messages à la place."""
        self.historique(messages)

    def resultats_conversations(self, texte, resultats):
        """Résultats d'une recherche dans les conversations : [{id, titre, extrait, modifiee_le}]."""

    def taches(self, liste):
        """Ta liste de tâches : [{id, texte, echeance, quand, faite, en_retard}] (à faire, puis faites)."""

    def parole(self, en_cours):
        """O.V.E.R. commence (True) ou finit (False) de parler à voix haute. Peut venir d'un autre fil."""

    def parametres(self, donnees):
        """Paramètres actuels (pour le panneau Paramètres de l'application)."""

    def fiche_cerveau(self, fiche):
        """Cerveau complet, pour le panneau Paramètres de l'application."""

    def transcription(self, resultat):
        """Ce que le micro a entendu, transcrit par whisper.cpp : {ok, texte, duree, duree_son, erreur, fichier}.
        Vient d'un autre fil."""

    def annonce(self, texte, erreur=False):
        """Message qui arrive tout seul, plus tard (installation de la voix). Peut venir d'un autre fil."""
        (self.erreur if erreur else self.info)(texte)


class InterfaceParlante:
    """Enveloppe une interface : tout passe, et ce qu'O.V.E.R. dit est aussi lu à voix haute."""

    def __init__(self, interface, voix):
        self._interface = interface
        self._voix = voix

    def __getattr__(self, nom):
        return getattr(self._interface, nom)

    def dire(self, texte):
        self._interface.dire(texte)
        self._voix.dire(texte)

    def texte(self, morceau):
        self._interface.texte(morceau)
        self._voix.flux(morceau)

    def fin_passage(self):
        self._interface.fin_passage()
        self._voix.fin_flux()

    def demander(self, question, valeur_actuelle="", choix=None, aide="", extrait=""):
        self._voix.dire(question)
        return self._interface.demander(question, valeur_actuelle, choix, aide, extrait)

    def alerte(self, texte):
        self._interface.alerte(texte)
        self._voix.dire(texte)


# --- Interruption (bouton Arrêter / Ctrl+C) ------------------------------------------

ETAT_INTERRUPTION = {"possible": False}


@contextlib.contextmanager
def zone_interruptible():
    """Marque les moments où l'arrêt est permis : lecture, écriture, recherche.
    L'application n'arrête le moteur que dans ces zones, jamais au milieu d'une sauvegarde."""
    ancien = ETAT_INTERRUPTION["possible"]
    ETAT_INTERRUPTION["possible"] = True
    try:
        yield
    finally:
        ETAT_INTERRUPTION["possible"] = ancien


# --- Journal du moteur ------------------------------------------------------
# llama-cpp-python 0.3.36 range mal les niveaux de journal de llama.cpp : en mode
# silencieux, il affiche les avertissements (comme « llama_context: setting new
# yarn_attn_factor… ») et cache les erreurs. On le remplace : rien n'est affiché,
# les erreurs sont gardées pour expliquer un éventuel échec de chargement.

NIVEAU_ERREUR_GGML = 4
NIVEAU_SUITE_GGML = 5
JOURNAL_ERREURS_MOTEUR = []
_dernier_niveau_journal = [0]


@llama_cpp.llama_log_callback
def journal_moteur(niveau, texte, donnees_utilisateur):
    if niveau != NIVEAU_SUITE_GGML:
        _dernier_niveau_journal[0] = niveau
    if _dernier_niveau_journal[0] == NIVEAU_ERREUR_GGML:
        JOURNAL_ERREURS_MOTEUR.append(texte.decode("utf-8", errors="replace"))
        del JOURNAL_ERREURS_MOTEUR[:-20]


llama_cpp.llama_log_set(journal_moteur, ctypes.c_void_p(0))


# --- Moteur -----------------------------------------------------------------

# Un seul passage dans le modèle à la fois : le préchauffage en arrière-plan et les réponses
# se le partagent.
VERROU_MODELE = threading.Lock()

def nombre_coeurs_physiques():
    """Les cœurs physiques donnent la meilleure vitesse ; l'hyperthreading n'aide pas ici."""
    import subprocess
    if plateforme.SUR_MAC:
        try:
            sortie = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.physicalcpu"], capture_output=True, text=True,
                                    check=True)
            return max(1, int(sortie.stdout.strip()))
        except (OSError, ValueError, subprocess.CalledProcessError):
            pass
    return max(1, (os.cpu_count() or 2) // 2)


def charger_modele(chemin_modele, nb_fils):
    debut = time.perf_counter()
    JOURNAL_ERREURS_MOTEUR.clear()
    try:
        modele = Llama(
            model_path=chemin_modele,
            n_ctx=reglages.TAILLE_CONTEXTE,
            n_batch=reglages.TAILLE_LOT_LECTURE,
            n_threads=nb_fils,
            n_threads_batch=nb_fils,
            n_gpu_layers=0,  # le GPU Intel du Mac 2017 n'apporte rien : tout passe par le processeur
            # llama-cpp-python compile Metal d'office sur Mac : sans ceci, llama.cpp peut envoyer les
            # gros calculs de la lecture au GPU intégré (copie des poids à chaque fois), bien plus lent
            op_offload=False,
            verbose=False,
        )
    except Exception as erreur:
        details = "".join(JOURNAL_ERREURS_MOTEUR[-5:]).strip()
        raise RuntimeError(f"{erreur}\n{details}" if details else str(erreur)) from erreur
    return modele, time.perf_counter() - debut


def compter_tokens_texte(modele, texte):
    return len(modele.tokenize(texte.encode("utf-8"), add_bos=False, special=False))


def compter_tokens(modele, historique):
    """Poids de la conversation en tokens (estimation : +8 par message pour le gabarit, +12 par note)."""
    return sum(compter_tokens_texte(modele, message["content"] + " ".join(message.get("notes") or [])) + 8
               + 12 * len(message.get("notes") or []) for message in historique)


def elaguer_historique(modele, historique, budget, garder_fin=1, cible=None):
    """Quand la conversation dépasse le budget, oublie les plus anciens échanges jusqu'à
    redescendre à la cible (par défaut 60 % du budget). Oublier fait tout relire au modèle
    (plusieurs dizaines de secondes sur un i5) : en faisant de la place d'un coup, ça n'arrive
    qu'une fois de temps en temps, au lieu de recommencer à chaque message.
    Le message système (position 0) et les garder_fin derniers messages restent toujours.
    Renvoie le nombre d'échanges oubliés."""
    if compter_tokens(modele, historique) <= budget:
        return 0
    cible = int(budget * 0.6) if cible is None else cible
    oublies = 0
    while len(historique) > 1 + garder_fin and compter_tokens(modele, historique) > cible:
        del historique[1:3]  # le plus ancien message utilisateur et la réponse qui le suit
        oublies += 1
    return oublies


def pour_le_modele(historique):
    """Ce que le modèle reçoit : le rôle et le contenu de chaque message (pas le texte d'affichage).
    Ses réponses lui sont rendues telles qu'il les a écrites, lignes [ACTION] comprises. Le compte
    rendu des actions (« ✓ Minuteur lancé… ») arrive au début du message suivant de l'utilisateur,
    comme une note du programme : placé dans ses propres réponses, il l'imitait et inventait des
    résultats (« Note créée » avant même la confirmation, une heure fausse…).
    La date et l'heure (et le briefing du jour) arrivent de la même façon, dans les « notes » du
    message : la consigne reste ainsi identique d'un jour à l'autre, et sa lecture peut être
    gardée sur le disque (memoire_modele.py)."""
    messages = []
    resultats = []
    for message in historique:
        contenu = message["content"]
        if message["role"] == "user":
            notes = resultats + list(message.get("notes") or [])
            if notes:
                contenu = f"(Programme O.V.E.R., pas l'utilisateur : {' ; '.join(notes)})\n{contenu}"
        resultats = message.get("resultats") or [] if message["role"] == "assistant" else []
        messages.append({"role": message["role"], "content": contenu})
    return messages


def retirer_actions(texte, contenus):
    """Retire de la réponse brute les lignes [ACTION] non exécutées (pas demandées, inconnues) :
    gardées, elles apprendraient au modèle à agir sans qu'on le lui demande."""
    if not contenus:
        return texte
    lignes = []
    for ligne in texte.split("\n"):
        trouve = MOTIF_BALISE.search(ligne)
        if trouve and trouve.group(1).lower() == "action" and nettoyer_contenu(ligne[trouve.end():]) in contenus:
            ligne = ligne[:trouve.start()].rstrip()
            if not ligne:
                continue
        lignes.append(ligne)
    return "\n".join(lignes).strip()


def compte_rendu(action, resultat):
    """Ce que le modèle apprend du résultat d'une action."""
    if resultat.note == "annulée par l'utilisateur":
        return f"action {action.nom} annulée par l'utilisateur"
    if not resultat.reussie:
        return f"échec de l'action {action.nom} : {resultat.message}"
    return "✓ " + (resultat.note or resultat.message)


def balise_action(action):
    """Action → « [ACTION] minuteur : 20 min | les pâtes » (la forme que le modèle doit écrire)."""
    arguments = " | ".join(a for a in action.arguments if a)
    return f"[ACTION] {action.nom}" + (f" : {arguments}" if arguments else "")


PHRASES_ACTIONS_DIRECTES = {
    "ouvrir_app": "J'ouvre {0}.", "ouvrir_site": "J'ouvre {0}.", "volume": "Je règle le son.",
    "heure": "Je regarde l'heure.", "minuteur": "Je lance le minuteur.",
}


def visible(texte):
    """Ce que l'utilisateur a vu d'une réponse : le texte sans les lignes [CERVEAU], [RECHERCHE], [ACTION]."""
    filtre = FiltreBalises()
    return (filtre.ajouter(texte) + filtre.terminer()).strip()


def generer_reponse(modele, historique, interface):
    """Envoie la conversation au modèle et transmet la réponse à l'interface au fil de l'eau.
    Les lignes [CERVEAU], [RECHERCHE] et [ACTION] sont retirées et rangées dans le filtre.
    Renvoie (texte brut, filtre, statistiques)."""
    debut = time.perf_counter()
    debut_lecture = debut
    instant_premier_mot = None
    morceaux = []
    raison_fin = None
    interrompu = False
    affiche = False
    filtre = FiltreBalises()

    # La zone d'arrêt est ouverte à l'intérieur du try : un arrêt, même au tout premier instant,
    # est toujours rattrapé ici.
    try:
        with zone_interruptible(), VERROU_MODELE:
            # si le préchauffage n'était pas fini, on l'a attendu : ce n'est pas de la lecture
            debut_lecture = time.perf_counter()
            flux = modele.create_chat_completion(
                messages=pour_le_modele(historique),
                max_tokens=reglages.TOKENS_REPONSE_MAX,
                temperature=reglages.TEMPERATURE,
                stream=True,
            )
            for morceau in flux:
                choix = morceau["choices"][0]
                contenu = choix["delta"].get("content")
                if contenu:
                    if instant_premier_mot is None:
                        instant_premier_mot = time.perf_counter()
                    morceaux.append(contenu)
                    visible = filtre.ajouter(contenu)
                    if visible:
                        interface.texte(visible)
                        affiche = True
                if choix.get("finish_reason"):
                    raison_fin = choix["finish_reason"]
    except KeyboardInterrupt:
        interrompu = True
    reste = filtre.terminer()
    if reste:
        interface.texte(reste)
        affiche = True
    interface.fin_passage()

    fin = time.perf_counter()
    # gardé tel quel (espaces compris) : rendu au modèle à l'identique, il n'aura pas à le relire
    texte = "".join(morceaux)
    debut_ecriture = instant_premier_mot or fin
    statistiques = {
        "duree_preparation": debut_lecture - debut,
        "duree_lecture": max(0.0, debut_ecriture - debut_lecture),
        "duree_ecriture": fin - debut_ecriture,
        "nb_tokens": compter_tokens_texte(modele, texte) if texte.strip() else 0,
        "coupee": raison_fin == "length",
        "interrompu": interrompu,
        "affiche": affiche,
    }
    return texte, filtre, statistiques


# --- Consigne ---------------------------------------------------------------

JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet",
        "août", "septembre", "octobre", "novembre", "décembre")

CONSIGNE_SANS_APPRENTISSAGE = (
    "Tu ne peux pas enregistrer toi-même de nouvelles informations dans ton cerveau : "
    "si l'utilisateur te demande de retenir quelque chose, dis-lui de taper /cerveau ajoute "
    "suivi de ce qu'il faut retenir."
)


def date_en_francais(jour):
    numero = "1er" if jour.day == 1 else str(jour.day)
    return f"{JOURS[jour.weekday()]} {numero} {MOIS[jour.month - 1]} {jour.year}"


def regles_de_base():
    # Pas de date ici : elle change chaque jour et obligerait à relire toute la consigne.
    # Le programme la donne au début des messages (voir Session.notes_du_message).
    texte = (
        "Réponds en français, clairement ; sois concis sauf demande contraire. Si tu ne sais pas, "
        "dis-le au lieu d'inventer. La date et l'heure te sont données par le programme dans les messages."
    )
    if not reglages.RECHERCHE_WEB:
        texte += " Tu n'as pas accès au web : si une question en dépend, dis-le."
    return texte


def construire_consigne(cerveau, nom_interface):
    parties = [
        identite.texte_pour_consigne(reglages.RECHERCHE_WEB, reglages.APPRENTISSAGE_AUTO,
                                     reglages.ACTIONS_MAC, nom_interface),
        regles_de_base(),
    ]
    if reglages.RECHERCHE_WEB:
        parties.append(web.consigne_recherche())
    if reglages.ACTIONS_MAC:
        parties.append(actions.consigne_actions())
    parties.append(cerveau.consigne_apprentissage() if reglages.APPRENTISSAGE_AUTO else CONSIGNE_SANS_APPRENTISSAGE)
    # cerveau vide : le dire, sinon un petit modèle invente un prénom (celui de son créateur, par exemple)
    parties.append(cerveau.texte_pour_consigne() or "Ton cerveau est vide : tu ne sais encore rien de l'utilisateur, "
                   "pas même son prénom.")
    return "\n\n".join(parties)


LIGNES_AIDE_ACTIONS = [
    ("ouvre Safari", "ouvre une app ou un site, tout de suite (aussi : volume 30, quelle heure est-il, minuteur 10 min)"),
    ("rappels", "demande-le simplement : « rappelle-moi demain à 9h d'appeler le garage »"),
]
LIGNES_AIDE_WEB = [
    ("/web requête", "cherche sur le web tout de suite (ou écris « cherche … »)"),
]
LIGNES_AIDE = [
    ("/cerveau", "ce que je sais de toi  ·  /cerveau aide : toutes les commandes du cerveau"),
    ("/cerveau ajoute âge : 30 ans", "ajoute une info ou un souvenir (« /cerveau ajoute j'ai un chat, Filou »)"),
    ("/cerveau modifie ville Paris", "change une info : prénom, activité, ville, passions, réponses"),
    ("/cerveau oublie 2", "retire le souvenir n° 2 (ou une info : /cerveau oublie ville)"),
    ("/conversations", "tes conversations gardées (numérotées)  ·  /nouvelle : en commencer une autre"),
    ("/ouvrir 2", "rouvre la conversation n° 2  ·  /renommer titre : renomme celle-ci"),
    ("/chercher Filou", "retrouve les conversations où on a parlé de Filou"),
    ("/supprimer 2", "efface la conversation n° 2 (je demande confirmation)"),
    ("/lire fichier", "ouvre un document (texte, Word…) : questions, « résume-le »  ·  application : glisse-le "
                      "dans la discussion (PDF aussi)  ·  /document fermer"),
    ("/tâches", "ta liste de tâches  ·  /tâche ajoute relancer le devis vendredi  ·  /fait 2  ·  /tâche aide"),
    ("/effacer", "efface la conversation ouverte et en commence une nouvelle (le cerveau est gardé)"),
    ("/quitter", "ferme le programme"),
]
LIGNES_AIDE_TACHES = [
    ("/tâches", "ta liste (à faire, puis faites)  ·  ou en phrase : « mes tâches », « qu'est-ce que j'ai à faire ? »"),
    ("/tâche ajoute texte", "« /tâche ajoute relancer le devis Dupont vendredi à 14h »  ·  ou : « note que je dois … »"),
    ("/fait 2", "coche la tâche n° 2 (/tâche défait 2 pour la décocher)  ·  ou : « la tâche 2 est faite »"),
    ("/tâche reporte 2 lundi", "change l'échéance (« demain à 9h », « le 12 », « sans date »)"),
    ("/tâche supprime 2", "retire la tâche n° 2  ·  /tâche vide : retire toutes les tâches faites"),
    ("Dates comprises", "aujourd'hui, ce soir, demain (matin), vendredi, lundi prochain, le 4, le 4 décembre, 4/12, "
                        "dans 3 jours, la semaine prochaine, à 14h, à midi"),
    ("Relances", "avec une heure : je te relance à l'heure dite (si je suis ouvert)  ·  /paramètres tâches non"),
]
LIGNES_AIDE_CERVEAU = [
    ("/cerveau", "affiche ce que je sais de toi (les souvenirs sont numérotés)"),
    ("/cerveau ajoute texte", "nouveau souvenir  ·  « /cerveau ajoute ville : Lyon » remplit la fiche"),
    ("/cerveau modifie info valeur", "change une info de la fiche, ou un souvenir : /cerveau modifie 2 nouveau texte"),
    ("/cerveau oublie n", "retire le souvenir n (plusieurs : 1 3)  ·  une info : oublie ville  ·  un mot : oublie garage"),
    ("/cerveau vide", "efface tout (je demande confirmation)"),
    ("/cerveau questions", "repasse les questions d'accueil"),
    ("Infos de la fiche", "prénom, relation (tu/vous), activité, ville, passions, réponses (courtes/détaillées)"),
    ("En anglais aussi", "add, set, delete, reset  ·  et sans le « / » : « cerveau add âge : 30 ans »"),
]

# Sous-commandes de /cerveau : nom interne → mots acceptés (français, anglais, raccourcis)
SOUS_COMMANDES_CERVEAU = {
    "voir": ("voir", "affiche", "liste", "show", "list"),
    "ajoute": ("ajoute", "ajouter", "ajout", "add", "+", "retiens", "retenir", "new", "nouveau"),
    "modifie": ("modifie", "modifier", "change", "changer", "corrige", "corriger", "set", "edit", "mets"),
    "oublie": ("oublie", "oublier", "supprime", "supprimer", "retire", "retirer", "efface", "effacer",
               "delete", "del", "remove", "rm", "-"),
    "vide": ("vide", "vider", "reset", "clear", "raz"),
    "questions": ("questions", "question", "quiz", "accueil"),
    "aide": ("aide", "help", "?"),
}


def sous_commande_cerveau(mot):
    mot = mot.lower().strip(" :")
    for nom, mots in SOUS_COMMANDES_CERVEAU.items():
        if mot in mots:
            return nom
    return None


# « je suis qui ? », « comment je m'appelle ? » : sans prénom dans le cerveau, la réponse vient du programme
# (un modèle de 3 milliards de paramètres invente volontiers un prénom, celui de son créateur par exemple)
MOTIF_QUI_SUIS_JE = re.compile(
    r"^(?:et\s+)?(?:moi\s*,?\s*)?(?:je\s+suis\s+qui|qui\s+(?:suis[- ]je|je\s+suis)|tu\s+me\s+connais"
    r"|tu\s+(?:sais|connais)\s+(?:qui\s+je\s+suis|mon\s+(?:pr[ée])?nom|comment\s+je\s+m['’]appelle)"
    r"|comment\s+je\s+m['’]appelle|(?:c['’]est\s+quoi|quel\s+est)\s+mon\s+(?:pr[ée])?nom)"
    r"(?:\s+(?:alors|déjà|deja))?[\s?!.…]*$", re.IGNORECASE)

# « tais-toi », « chut » : O.V.E.R. arrête de parler (« silence » reste « coupe le son du Mac »)
_TACHE = r"t[âa]ches?"
_LISTE = rf"(?:ma\s+liste(?:\s+de\s+{_TACHE})?|mes\s+{_TACHE}|la\s+liste(?:\s+de\s+mes\s+{_TACHE}|\s+des\s+{_TACHE})?)"
MOTIF_TACHE_AJOUT = re.compile(
    r"^(?:(?:peux[- ]tu|tu peux|pourrais[- ]tu)\s+)?(?:note|notes|noter|ajoute|ajouter|rajoute|mets|inscris)(?:[- ]moi)?\s+"
    rf"(?:(?:dans|à|a|sur)\s+{_LISTE}\s*:?\s*|(?:une|la|cette)\s+{_TACHE}\s*:?\s*|que\s+je\s+dois\s+"
    r"|qu['’]il\s+(?:me\s+)?faut\s+(?:que\s+je\s+)?)(?P<texte>.+)$", re.IGNORECASE)
MOTIF_TACHE_AJOUT_FIN = re.compile(
    rf"^(?:ajoute|rajoute|mets|note|inscris)\s+(?P<texte>.+?)\s+(?:dans|à|a|sur)\s+{_LISTE}[\s.!]*$", re.IGNORECASE)
MOTIF_TACHE_LISTE = re.compile(
    rf"^(?:(?:montre|affiche|donne|lis|liste)(?:[- ]moi)?\s+)?(?:{_LISTE}|les\s+{_TACHE})[\s?.!]*$"
    r"|^qu['’]est[- ]ce\s+que\s+j['’]ai\s+(?:à|a)\s+faire(?:\s+(?:aujourd['’]hui|demain|cette\s+semaine))?[\s?.!]*$",
    re.IGNORECASE)
MOTIF_TACHE_FAITE_NUMERO = re.compile(
    rf"^(?:la\s+)?{_TACHE}\s+(?:n[°o]\s*)?(?P<n>\d+)\s+(?:est\s+)?(?:faite|finie|termin[ée]e)[\s.!]*$", re.IGNORECASE)
MOTIF_TACHE_FAITE_TEXTE = re.compile(
    r"^(?:c['’]est\s+fait|j['’]ai\s+(?:fini|fait|termin[ée]))\s*(?::|pour|de|d['’])?\s*(?P<quoi>.{3,})$", re.IGNORECASE)
MOTIF_TAIRE = re.compile(r"^(?:tais[- ]?toi|taisez[- ]vous|chut+|stop|arr[êe]te de parler|ferme[- ]la)[\s.!]*$",
                         re.IGNORECASE)
MOTIF_BRIEFING = re.compile(r"^(?:(?:mon |le |fais(?:-moi)? (?:le |mon )?)?briefing|le point du jour)[\s.!?]*$",
                            re.IGNORECASE)
VERBES_DEMANDE = {"donne", "donnes", "donner", "fais", "fait", "faire", "lance", "montre", "dis", "lis", "affiche",
                  "redonne", "refais", "veux", "voudrais", "aimerais", "peux", "voir", "quel", "quoi"}
MOTS_REGLAGE = ("desactiv", "activ", "regl", "param", "coupe", "arret", "supprim", "enleve", "change", "modifi",
                "pourquoi", "comment", "c est quoi", "qu est ce", "explique", "definition", "quand")


def est_demande_de_briefing(saisie):
    """« briefing », « donne-moi le brinfing du jour », « fais le point » → True (fautes de frappe
    comprises), sans le confondre avec « désactive le briefing » ou « c'est quoi un briefing ? »."""
    if MOTIF_BRIEFING.match(saisie):
        return True
    simple = forme_nom(saisie)
    mots = simple.split()
    if not mots or len(mots) > 10 or any(m in simple for m in MOTS_REGLAGE):
        return False
    import difflib
    proche = any(m == "brief" or difflib.SequenceMatcher(None, m, "briefing").ratio() >= 0.75 for m in mots)
    point = "point du jour" in simple or re.search(r"\bfais? (moi )?le point\b", simple) is not None
    if not (proche or point):
        return False
    return len(mots) <= 4 or point or bool(VERBES_DEMANDE & set(mots)) or "du jour" in simple \
        or "du matin" in simple or "aujourd hui" in simple

LIGNES_AIDE_REGLAGES = [
    ("/paramètres", "tous les paramètres : briefing, voix, web, actions, mémoire, créativité… (application : "
                    f"{plateforme.PROFIL.touche_parametres})"),
    ("/voix", f"lire les réponses à voix haute ({plateforme.VOIX_SYSTEME}) : on / off  ·  /voix liste, /voix thomas, "
              "/voix test, /voix plus (en avoir d'autres)"),
    ("/écoute", f"reconnaissance du micro {plateforme.SUR_LA_MACHINE} (whisper.cpp) : état  ·  /écoute installer, "
                "/écoute précis, "
                "/écoute rapide, /écoute fichier.wav"),
    ("/démarrage", "ouvrir O.V.E.R. avec ta session : /démarrage oui | non | discret  ·  arrière-plan : "
                   "/paramètres arrière-plan oui"),
    ("/tais-toi", "arrête de parler (ou écris « chut », ou un nouveau message)"),
    ("/briefing", "le point du jour, tout de suite (ou écris « briefing »)"),
]


# --- La session de discussion ------------------------------------------------

VERSION_CONVERSATION = 2   # format de conversation.json

class Session:
    """Tout ce qui vit pendant une discussion : modèle, cerveau, historique."""

    def __init__(self, modele, cerveau, interface, chemin_conversation=None, parametres=None, sauvegarde=None,
                 tokens_recharges=0):
        self.modele = modele
        self.cerveau = cerveau
        self.parametres = parametres or Parametres.charger(
            os.path.join(os.path.dirname(os.path.abspath(cerveau.chemin)), "parametres.json"))
        self.voix = Voix(self.parametres, signaler=interface.parole)
        self.ecoute = module_ecoute.MoteurEcoute()      # micro de l'application → texte, sur le Mac
        self.interface_brute = interface
        self.interface = InterfaceParlante(interface, self.voix)   # ce qu'il dit est aussi lu, si la voix est active
        self.sauvegarde = sauvegarde    # mémoire du modèle sur le disque (memoire_modele.Sauvegarde) ou None
        # conversations gardées : le dossier conversations/ à côté du cerveau ; conversation.json (avant la 0.2)
        self.chemin_conversation = chemin_conversation
        self.archive = (module_conversations.Archive(os.path.join(os.path.dirname(os.path.abspath(chemin_conversation)),
                                                                  "conversations")) if chemin_conversation else None)
        self.conversation = module_conversations.Conversation()   # celle qui est ouverte
        self.anciens = []               # ses messages trop anciens pour la mémoire du modèle (gardés et affichés)
        self.occupe = False             # un tour de parole est en cours (on ne change pas de conversation)
        # ta liste de tâches (taches.json, à côté du cerveau) ; relancée par un fil qui surveille les échéances
        self.taches = module_taches.ListeTaches.charger(
            os.path.join(os.path.dirname(os.path.abspath(cerveau.chemin)), "taches.json"))
        self._verrou_taches = threading.Lock()
        self._surveillance_taches = False
        actions.AJOUTER_TACHE = self.ajouter_tache   # action « tache » proposée par le modèle
        self.document = None            # document ouvert (documents.Document) : questions et résumés dessus
        self.notes_en_attente = []      # notes du programme pour le prochain message (briefing…)
        self.derniere_heure_donnee = None
        self._verrou_prechauffage = threading.Lock()
        self._prechauffage_demande = False
        self._prechauffage_actif = False
        self.tokens_recharges = tokens_recharges   # tokens retrouvés dans la mémoire enregistrée sur le disque
        self.budget = reglages.TAILLE_CONTEXTE - reglages.TOKENS_REPONSE_MAX - reglages.MARGE_SECURITE
        self.limite_cerveau = self.budget // 2  # le cerveau ne doit pas prendre plus de la moitié de la mémoire
        self.historique = [{"role": "system", "content": self.consigne()}]
        # Ce qui est appris en discutant est enregistré tout de suite, mais la consigne n'est
        # mise à jour qu'au prochain /effacer ou élagage : l'information est déjà dans la
        # conversation, et changer la consigne obligerait le modèle à tout relire (lent sur un i5).
        self.consigne_en_retard = False
        # minuteurs d'O.V.E.R. : gardés dans parametres.json, retrouvés au prochain lancement
        actions.AU_CHANGEMENT_MINUTEURS = self.garder_minuteurs
        self.nb_repris = 0
        self.probleme_reprise = ""
        self.note_reprise = ""
        if reglages.GARDER_CONVERSATION and chemin_conversation:
            self.reprendre_conversation()

    # --- outils ---

    def consigne(self):
        return construire_consigne(self.cerveau, self.interface.nom)

    def tokens(self, texte):
        return compter_tokens_texte(self.modele, texte)

    def rafraichir_consigne(self):
        self.historique[0]["content"] = self.consigne()
        self.consigne_en_retard = False

    def prechauffer(self):
        """Fait lire au modèle la consigne et la conversation en arrière-plan, pendant que
        l'utilisateur écrit : la réponse suivante n'aura plus que son message à lire.
        Sur un i5 2 cœurs, la consigne seule représente plusieurs dizaines de secondes de lecture ;
        avec la mémoire rechargée du disque, il ne lit que ce qui a changé depuis la dernière fois.
        Plusieurs demandes rapprochées (réglages du cerveau…) ne donnent qu'une seule lecture."""
        with self._verrou_prechauffage:
            self._prechauffage_demande = True
            if self._prechauffage_actif:
                return
            self._prechauffage_actif = True
        self.interface.preparation(True)

        def lire():
            while True:
                with self._verrou_prechauffage:
                    if not self._prechauffage_demande:
                        self._prechauffage_actif = False
                        break
                    self._prechauffage_demande = False
                with VERROU_MODELE:
                    historique = list(self.historique)
                    if historique[-1]["role"] != "user":
                        historique.append({"role": "user", "content": "."})
                    try:
                        self.modele.create_chat_completion(messages=pour_le_modele(historique),
                                                           max_tokens=1, temperature=0.0)
                    except Exception:
                        pass  # simple optimisation : en cas d'échec, la vraie réponse relira tout
            self.interface.preparation(False)
            if self.sauvegarde:
                self.sauvegarde.demander()

        threading.Thread(target=lire, name="prechauffage", daemon=True).start()

    def garder_minuteurs(self, liste):
        """Liste des minuteurs en cours, rangée dans parametres.json (lisible par toi seul)."""
        if liste or self.parametres.etat.get("minuteurs"):
            self.parametres.etat["minuteurs"] = liste
            try:
                self.parametres.sauvegarder()
            except OSError:
                pass

    def reprendre_minuteurs(self):
        """Au lancement : relance les minuteurs encore en cours, annonce ceux qui ont sonné pendant la fermeture."""
        gardes = self.parametres.etat.get("minuteurs")
        if not isinstance(gardes, list) or not gardes:
            return
        maintenant = datetime.datetime.now()
        self.parametres.etat["minuteurs"] = []
        relances, passes = 0, []
        for garde in gardes[:20]:
            try:
                fin = datetime.datetime.fromisoformat(str(garde["fin"]))
                motif = str(garde.get("motif") or "")[:40]
                secondes = float(garde.get("secondes") or 0)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if fin > maintenant:
                actions.armer_minuteur(fin, motif, secondes, self.interface.alerte)
                relances += 1
            elif maintenant - fin < datetime.timedelta(days=1):
                passes.append(f"{actions.heure_fr(fin)}{' (' + motif + ')' if motif else ''}")
        if passes:
            self.interface.info("Pendant que j'étais fermé, minuteur terminé à " + ", ".join(passes) + ".")
        if relances:
            self.interface.info(f"{relances} minuteur(s) en cours retrouvé(s) : ils sonneront à l'heure prévue.")
        self.garder_minuteurs(actions.minuteurs_en_cours())

    def terminer(self):
        """Fin du programme : se taire et garder la dernière lecture du modèle sur le disque."""
        self._surveillance_taches = False
        self.voix.fermer()
        if self.sauvegarde and self.sauvegarde.actif:
            with VERROU_MODELE:
                self.sauvegarde.enregistrer_maintenant()

    def notes_du_message(self):
        """Notes du programme jointes au message de l'utilisateur : la date et l'heure (au premier
        message, quand le jour change ou toutes les 20 minutes), et ce qui attendait (briefing…)."""
        notes = list(self.notes_en_attente)
        self.notes_en_attente = []
        maintenant = datetime.datetime.now()
        derniere = self.derniere_heure_donnee
        if derniere is None or derniere.date() != maintenant.date() or maintenant - derniere >= datetime.timedelta(minutes=20):
            notes.insert(0, f"nous sommes le {date_en_francais(maintenant)}, il est {actions.heure_fr(maintenant)}")
            self.derniere_heure_donnee = maintenant
        return notes

    # --- conversations gardées d'un lancement à l'autre (conversations.py) ---

    def reprendre_conversation(self):
        """Au lancement : rouvre la conversation laissée ouverte (avant la 0.2 : conversation.json)."""
        archive = self.archive
        if archive is None:
            return
        ancienne = archive.reprendre_ancienne(self.chemin_conversation)
        if archive.probleme:
            if "illisible" in archive.probleme:
                self.probleme_reprise = archive.probleme
            else:
                self.note_reprise = archive.probleme
            archive.probleme = ""
        ident = self.parametres.etat.get("conversation")
        conversation = archive.charger(ident) if ident else ancienne
        if archive.probleme:
            self.probleme_reprise = archive.probleme
            archive.probleme = ""
        if conversation is None:
            return
        self.conversation = conversation
        self.charger_messages(conversation.messages, self.tokens_recharges)
        self.retenir_conversation_ouverte()
        self.nb_repris = conversation.nb_echanges()

    def charger_messages(self, messages, tokens_recharges=0):
        """Met la fin de la conversation dans la mémoire du modèle ; le début reste affiché et gardé.
        Mémoire rechargée du disque : tout ce qui tient, car c'est ce que le modèle avait déjà lu (rien à
        relire). Sinon, seulement la fin (REPRISE_MAX_TOKENS) : tout serait à relire, lentement sur un i5."""
        fin = list(messages)
        if tokens_recharges:
            limite = reglages.TAILLE_CONTEXTE - reglages.MARGE_SECURITE
            while fin and compter_tokens(self.modele, [self.historique[0]] + fin) > limite:
                del fin[0:2]
        else:
            while fin and compter_tokens(self.modele, fin) > reglages.REPRISE_MAX_TOKENS:
                del fin[0:2]
        self.anciens = list(messages[:len(messages) - len(fin)])
        del self.historique[1:]
        self.historique.extend(fin)

    def retenir_conversation_ouverte(self):
        """Note dans parametres.json la conversation ouverte, pour la rouvrir au prochain lancement."""
        if self.parametres.etat.get("conversation") != self.conversation.ident:
            self.parametres.etat["conversation"] = self.conversation.ident
            try:
                self.parametres.sauvegarder()
            except OSError:
                pass

    def sauver_conversation(self):
        """Enregistre la conversation ouverte (écriture sûre, lisible par toi seul)."""
        if not (reglages.GARDER_CONVERSATION and self.archive):
            return
        conversation = self.conversation
        conversation.messages = self.anciens + self.historique[1:]
        if conversation.titre_auto:
            premier = next((module_conversations.texte_visible(message) for message in conversation.messages
                            if message["role"] == "user" and module_conversations.texte_visible(message)), "")
            conversation.titre = module_conversations.titre_automatique(premier)
        conversation.modifiee_le = module_conversations.maintenant()
        try:
            if self.archive.enregistrer(conversation):
                self.retenir_conversation_ouverte()
        except OSError as erreur:
            self.interface.erreur(f"Impossible d'enregistrer la conversation : {erreur}")

    def vider_memoire_conversation(self):
        """Repart d'une conversation vierge dans la mémoire du modèle (le cerveau est gardé)."""
        self.document = None   # le document allait avec la conversation d'avant
        del self.historique[1:]
        self.anciens = []
        self.derniere_heure_donnee = None
        if self.sauvegarde:
            self.sauvegarde.oublier()   # elle contenait la conversation

    def effacer_conversation(self):
        """/effacer : la conversation ouverte est effacée pour de bon, une nouvelle commence."""
        self.vider_memoire_conversation()
        if self.archive:
            self.archive.effacer(self.conversation.ident)
        self.conversation = module_conversations.Conversation()
        if self.chemin_conversation and os.path.exists(self.chemin_conversation):
            try:
                os.remove(self.chemin_conversation)   # celle d'avant la 0.2, si elle traîne encore
            except OSError:
                pass

    def nouvelle_conversation(self):
        """Une nouvelle conversation, vide ; l'autre reste dans la liste (déjà enregistrée)."""
        if not self.conversation.messages and len(self.historique) == 1:
            return False   # déjà une conversation vierge
        self.sauver_conversation()
        self.vider_memoire_conversation()
        self.conversation = module_conversations.Conversation()
        self.rafraichir_consigne()
        self.prechauffer()
        return True

    def ouvrir_conversation(self, ident):
        """Ouvre une conversation de la liste. Renvoie un message d'erreur, ou "" si c'est fait."""
        if not self.archive:
            return "Les conversations ne sont pas gardées (/paramètres conversation oui)."
        if ident == self.conversation.ident:
            return ""
        conversation = self.archive.charger(ident)
        self.archive.probleme = ""
        if conversation is None:
            return "Cette conversation n'existe plus."
        self.sauver_conversation()
        self.vider_memoire_conversation()
        self.conversation = conversation
        self.rafraichir_consigne()
        self.charger_messages(conversation.messages)
        self.retenir_conversation_ouverte()
        self.prechauffer()   # le modèle relit la fin de cette conversation pendant que tu la regardes
        return ""

    def renommer_conversation(self, ident, titre):
        """Donne un titre choisi à une conversation (la tienne ou une autre de la liste)."""
        titre = " ".join(str(titre or "").split())[:module_conversations.LONGUEUR_TITRE_MAX]
        if not titre:
            return "Donne un titre : /renommer Vacances en Bretagne"
        if ident == self.conversation.ident:
            self.conversation.titre, self.conversation.titre_auto = titre, False
            if self.conversation.messages or len(self.historique) > 1:
                self.sauver_conversation()
            return ""
        conversation = self.archive.charger(ident) if self.archive else None
        if conversation is None:
            return "Cette conversation n'existe plus."
        conversation.titre, conversation.titre_auto = titre, False
        try:
            self.archive.enregistrer(conversation)
        except OSError as erreur:
            return f"Impossible de renommer : {erreur}"
        return ""

    def supprimer_conversation(self, ident):
        """Efface une conversation pour de bon. Si c'est celle qui est ouverte, une nouvelle commence."""
        if ident == self.conversation.ident:
            self.effacer_conversation()
            self.rafraichir_consigne()
            self.prechauffer()
            return True
        return bool(self.archive and self.archive.effacer(ident))

    def liste_conversations(self):
        """Les conversations gardées, la plus récente d'abord ; la conversation ouverte en fait toujours partie
        (même vide, pas encore enregistrée)."""
        liste = self.archive.liste(self.conversation.ident) if self.archive else []
        if not any(element["courante"] for element in liste):
            liste.insert(0, self.conversation.resume(self.conversation.ident))
        return liste

    def envoyer_conversations(self):
        self.interface_brute.conversations(self.liste_conversations(), self.conversation.ident)

    def montrer_conversation(self):
        """L'écran montre la conversation ouverte, en entier."""
        self.interface_brute.conversation_ouverte(self.conversation.ident, self.conversation.titre,
                                                  self.messages_affichables())
        self.envoyer_conversations()

    def messages_affichables(self):
        """La conversation ouverte en entier (même ce que le modèle a oublié), telle que l'utilisateur l'a vue."""
        liste = []
        for message in self.anciens + self.historique[1:]:
            if message["role"] == "user":
                texte = message.get("affichage", message["content"])
                if texte:
                    liste.append(("utilisateur", texte))
            else:
                texte = message.get("affichage")
                texte = visible(message["content"]) if texte is None and "affichage" not in message else texte
                if texte:
                    liste.append(("over", texte))
        return liste

    # --- actions sur le Mac ---

    def executer_action(self, action, confirmer=False):
        """Demande confirmation si besoin (toujours si confirmer est vrai), puis exécute. Renvoie un actions.Resultat."""
        question = actions.question_de_confirmation(action, forcer=confirmer)
        if question:
            texte_question, extrait = question
            reponse = self.interface.demander(texte_question, choix=[("Oui", "o"), ("Non", "n")], extrait=extrait)
            decision, _ = interpreter_confirmation(reponse or "")
            if decision != "oui":
                self.interface.info("D'accord, je ne fais rien.")
                return actions.Resultat(False, "Action annulée.", "annulée par l'utilisateur")
        try:
            with zone_interruptible():
                return actions.executer(action, signaler=self.interface.alerte)
        except KeyboardInterrupt:
            return actions.Resultat(False, "Action interrompue.", "interrompue")

    def annoncer(self, resultat):
        if resultat.note == "annulée par l'utilisateur":
            return
        if not resultat.reussie:
            self.interface.erreur(resultat.message)
        elif resultat.contenu:
            self.interface.dire(resultat.message)
        else:
            self.interface.info("✓ " + resultat.message)

    def action_directe(self, saisie, action):
        """Demande simple (« ouvre Safari ») : exécutée tout de suite, sans passer par le modèle."""
        resultat = self.executer_action(action)
        if resultat.reussie and not resultat.contenu:
            self.interface.dire(resultat.message)
        else:
            self.annoncer(resultat)
        # le modèle voit l'échange sous la forme qu'il doit suivre : une phrase, la ligne [ACTION],
        # et le résultat donné par le programme au message suivant
        phrase = PHRASES_ACTIONS_DIRECTES.get(action.nom, "Je m'en occupe.").format(action.argument(0))
        self.historique.append({"role": "user", "content": saisie, "affichage": saisie})
        self.historique.append({"role": "assistant", "content": f"{phrase}\n{balise_action(action)}",
                                "affichage": resultat.message, "resultats": [compte_rendu(action, resultat)]})
        self.sauver_conversation()

    def cerveau_trop_gros(self):
        return self.tokens(self.cerveau.texte_pour_consigne()) > self.limite_cerveau

    def enregistrer_cerveau(self):
        try:
            self.cerveau.sauvegarder()
            return True
        except OSError as erreur:
            self.interface.erreur(f"Impossible d'enregistrer le cerveau : {erreur}")
            return False

    def poser_question_cerveau(self, question, valeur_actuelle="", choix=None):
        """Questions du cerveau : les choix proposés, plus « Passer » et « Plus tard »."""
        boutons = list(choix or []) + [("Passer", ""), ("Plus tard", None)]
        reponse = self.interface.demander(question, valeur_actuelle, boutons)
        if reponse is not None and reponse.strip().startswith("/"):
            return None  # /plus-tard ou toute autre commande : on arrête les questions
        return reponse

    def faire_de_la_place(self, garder_fin):
        if self.consigne_en_retard and compter_tokens(self.modele, self.historique) > self.budget:
            self.rafraichir_consigne()  # le modèle va tout relire de toute façon : on en profite
        avant = self.historique[1:]
        oublies = elaguer_historique(self.modele, self.historique, self.budget, garder_fin)
        # les échanges oubliés sont toujours les plus anciens : ils restent dans la conversation gardée
        self.anciens.extend(avant[:len(avant) - (len(self.historique) - 1)])
        if oublies:
            self.interface.info(f"(mémoire pleine : {oublies} ancien(s) échange(s) oublié(s))")

    def resultats_qui_tiennent(self, recherche, prefixe, autres_messages):
        """Les résultats web mis en forme, raccourcis si besoin pour tenir dans la mémoire du modèle."""
        taille_max = reglages.TAILLE_RESULTATS
        for taille in (taille_max, taille_max * 2 // 3, taille_max // 3):
            contenu = prefixe + recherche.pour_modele(taille)
            essai = [self.historique[0]] + autres_messages + [{"role": "user", "content": contenu}]
            if compter_tokens(self.modele, essai) <= self.budget:
                return contenu
        return None

    def lancer_recherche(self, requete, message_utilisateur=None):
        """Cherche sur le web. Renvoie None si l'utilisateur annule.
        message_utilisateur : donné quand la recherche est demandée par le modèle. Une adresse qu'il a écrite
        n'est lue directement que si l'utilisateur a cité ce site ; sinon seul le nom du site part, vers le
        moteur de recherche (une page piégée ne peut pas faire envoyer des données dans une adresse)."""
        lecture_directe = True
        if message_utilisateur is not None and web.est_adresse(requete) \
                and not web.adresse_citee(requete, message_utilisateur):
            requete, lecture_directe = web.hote(requete) or requete, False
        self.interface.recherche_debut(requete)
        debut = time.perf_counter()
        try:
            with zone_interruptible():
                recherche = web.rechercher(
                    requete, nombre=reglages.NOMBRE_RESULTATS, max_page=reglages.TAILLE_PAGE,
                    adresse_searxng=reglages.ADRESSE_SEARXNG, lecture_directe=lecture_directe)
        except KeyboardInterrupt:
            self.interface.recherche_fin(None)
            return None
        recherche.duree = time.perf_counter() - debut
        self.interface.recherche_fin(recherche)
        return recherche

    # --- démarrage ---

    def demarrer(self):
        """Accueil : alerte éventuelle, questions si le cerveau est vide, sinon bonjour."""
        cerveau = self.cerveau
        self.verifier_voix()
        self.verifier_demarrage()
        self.reprendre_minuteurs()
        if cerveau.alerte:
            self.interface.erreur(cerveau.alerte)
        if self.parametres.alerte:
            self.interface.erreur(self.parametres.alerte)
        if self.taches.alerte:
            self.interface.erreur(self.taches.alerte)
            self.taches.alerte = ""
        if self.tokens_recharges:
            self.interface.info(f"Mémoire du modèle rechargée : {self.tokens_recharges} tokens déjà lus, "
                                "pas besoin de tout relire.")
        if self.probleme_reprise:
            self.interface.erreur(self.probleme_reprise)
        if self.note_reprise:
            self.interface.info(self.note_reprise)
        if self.nb_repris:
            self.interface.historique(self.messages_affichables())
            self.interface.info(f"Conversation reprise ({self.nb_repris} échange(s)) · /nouvelle pour en commencer "
                                "une autre")
        self.envoyer_conversations()
        self.envoyer_taches()
        self.annoncer_taches_du_jour()
        self.demarrer_surveillance_taches()
        if cerveau.est_vide():
            self.interface.dire("Mon cerveau est vide : je ne sais encore rien de la personne qui me parle. "
                                "Faisons connaissance en quelques questions.")
            if self.interface.astuces_clavier:
                self.interface.info("Entrée : passer une question  ·  /plus-tard : remettre ça au prochain lancement")
            if questionnaire(cerveau, self.poser_question_cerveau, self.interface.dire):
                self.enregistrer_cerveau()
                self.rafraichir_consigne()
            else:
                self.interface.info("Pas de souci : je reposerai les questions au prochain lancement.")
            self.prechauffer()
        else:
            self.prechauffer()   # la lecture démarre tout de suite, pendant le briefing éventuel
            if self.parametres["briefing"] == "ouverture":
                self.faire_briefing()
            elif cerveau.prenom():
                self.interface.dire(f"Bonjour {cerveau.prenom()} !")
        if self.cerveau_trop_gros():
            self.interface.erreur("Mon cerveau est très chargé et laisse peu de place à la conversation. "
                                  "Fais du tri avec /cerveau oublie.")

    def faire_briefing(self):
        """Le point du jour (date, météo, agenda, rappels), assemblé par le programme."""
        self.interface.info("Je prépare ton briefing…")
        try:
            lignes = briefing.composer(self.parametres, self.cerveau, liste_taches=self.taches)
        except Exception as erreur:   # le briefing ne doit jamais empêcher de discuter
            self.interface.erreur(f"Briefing impossible : {erreur}")
            return
        self.interface.dire("\n".join(lignes))
        # le modèle le saura au prochain message, pour pouvoir en parler (sans le répéter)
        self.notes_en_attente.append("briefing du jour déjà affiché juste avant, ne le répète pas ; "
                                     "sers-t'en seulement si on te pose une question dessus : " + " ".join(lignes[1:]))
        self.parametres.etat["taches_annoncees_le"] = datetime.date.today().isoformat()   # déjà dans le briefing
        self.parametres.noter_briefing()

    # --- un tour de parole ---

    def recevoir(self, saisie):
        """Point d'entrée : un message ou une commande. Renvoie False pour quitter."""
        self.occupe = True
        try:
            return self._recevoir(saisie)
        finally:
            self.occupe = False

    def _recevoir(self, saisie):
        saisie = saisie.strip()
        if not saisie:
            return True
        if len(saisie) > reglages.LONGUEUR_MAX_MESSAGE:
            # vérifié avant tout : un texte géant sans espace bloquerait le découpage en tokens plusieurs minutes
            taille, maximum = (f"{n:,}".replace(",", " ") for n in (len(saisie), reglages.LONGUEUR_MAX_MESSAGE))
            self.interface.erreur(f"Message trop long ({taille} caractères, {maximum} au plus) : raccourcis-le.")
            return True
        self.voix.taire()   # un nouveau message coupe la parole
        if saisie.startswith("/"):
            return self.commande(saisie)
        if MOTIF_TAIRE.match(saisie):
            self.interface_brute.info("D'accord, je me tais.")
            return True
        if est_demande_de_briefing(saisie):
            self.faire_briefing()   # assemblé par le programme : une seule fois, et rien d'inventé
            return True
        if self.parametres["briefing"] == "quotidien" and not self.parametres.briefing_deja_fait_aujourdhui():
            self.faire_briefing()   # premier message de la journée (le point des tâches en fait partie)
        else:
            self.annoncer_taches_du_jour()
        if self.phrase_de_taches(saisie):
            return True
        if self.reponse_qui_suis_je(saisie):
            return True
        mots = saisie.split(maxsplit=1)
        if mots[0].lower() == "cerveau" and (len(mots) == 1 or sous_commande_cerveau(mots[1].split()[0])):
            return self.commande("/" + saisie)   # « cerveau add âge : 30 ans » marche aussi sans le « / »
        if reglages.ACTIONS_MAC:
            action = actions.extraire_commande_directe(saisie)
            if action:
                self.action_directe(saisie, action)
                return True
        if self.document is not None and module_documents.est_demande_de_resume(saisie) and (
                module_documents.parle_du_document(saisie) or len(saisie) <= 60):
            self.resumer_document(saisie)
            return True
        requete = web.extraire_demande_recherche(saisie) if reglages.RECHERCHE_WEB else None
        extraits = None if requete else self.extraits_du_document(saisie)
        self.repondre(saisie, requete_directe=requete, extraits=extraits)
        return True

    def repondre(self, saisie, requete_directe=None, extraits=None, introduction=None):
        """Répond à un message. Avec requete_directe, la recherche web est faite avant la réponse ;
        sinon le modèle peut en demander une par une ligne [RECHERCHE]. extraits : passages du document ouvert
        (liste, du plus utile au moins utile n'est pas garanti : ils sont dans l'ordre du document), joints au
        message ; ils sont raccourcis si la mémoire du modèle manque de place."""
        interface = self.interface
        taille_avant = len(self.historique)
        duree_recherche = 0.0
        sources = []

        contenu = saisie
        if requete_directe:
            recherche = self.lancer_recherche(requete_directe)
            if recherche is None:
                return
            contenu = self.resultats_qui_tiennent(recherche, saisie + "\n\n", [])
            if contenu is None:
                interface.erreur("Message trop long pour la mémoire du modèle. Raccourcis-le.")
                return
            duree_recherche = recherche.duree
            sources = recherche.sources()

        message = {"role": "user", "content": contenu, "affichage": saisie}
        if extraits:
            message["content"] = self.message_avec_extraits(saisie, extraits, introduction)
        if requete_directe:
            message["web"] = True
        if compter_tokens(self.modele, [self.historique[0], message]) > self.budget:
            # vérifié avant d'élaguer : un message refusé ne fait rien oublier
            interface.erreur(f"Message trop long pour la mémoire du modèle "
                             f"(environ {self.budget} tokens maximum). Raccourcis-le.")
            return
        notes = self.notes_du_message()
        if notes:
            message["notes"] = notes
        self.historique.append(message)
        self.faire_de_la_place(garder_fin=1)

        reponse_avant_recherche = None   # 1er passage du modèle, quand il a demandé une recherche
        try:
            texte, filtre, statistiques = generer_reponse(self.modele, self.historique, interface)
            faits = filtre.contenus("cerveau")
            demandes = filtre.contenus("recherche")
            actions_demandees = filtre.contenus("action")

            if reglages.RECHERCHE_WEB and not requete_directe and demandes and not statistiques["interrompu"]:
                # Le modèle demande une recherche : on la fait, puis il répond avec les résultats.
                reponse_avant_recherche = {"role": "assistant", "content": texte, "affichage": visible(texte)}
                self.historique.append(reponse_avant_recherche)
                recherche = self.lancer_recherche(demandes[0], message_utilisateur=saisie)
                if recherche is None:
                    del self.historique[taille_avant:]
                    return
                # place calculée avec la question et la demande seulement : les vieux échanges seront élagués
                contenu = self.resultats_qui_tiennent(recherche, "", self.historique[-2:])
                if contenu is None:
                    contenu = recherche.pour_modele(reglages.TAILLE_RESULTATS // 3)
                self.historique.append({"role": "user", "content": contenu, "affichage": None, "web": True})
                self.faire_de_la_place(garder_fin=3)
                premier = statistiques
                texte, filtre, statistiques = generer_reponse(self.modele, self.historique, interface)
                statistiques["duree_lecture"] += premier["duree_lecture"] + premier["duree_ecriture"]
                statistiques["duree_preparation"] += premier["duree_preparation"]
                duree_recherche = recherche.duree
                sources = recherche.sources()
                faits += [fait for fait in filtre.contenus("cerveau") if fait not in faits]
                actions_demandees += [a for a in filtre.contenus("action") if a not in actions_demandees]
        except Exception as erreur:  # erreur du moteur : on annule ce tour sans quitter
            interface.fin_passage()
            interface.erreur(f"Erreur du moteur : {erreur}")
            del self.historique[taille_avant:]
            return

        if not statistiques["affiche"] and not statistiques["interrompu"] and not actions_demandees:
            interface.dire("Je n'ai pas de réponse à donner.")
        if texte.strip():
            self.historique.append({"role": "assistant", "content": texte, "affichage": visible(texte)})
        else:
            del self.historique[taille_avant:]  # rien n'a été répondu : on annule le tour
        statistiques["duree_recherche"] = duree_recherche
        interface.fin_reponse(sources, statistiques)
        if statistiques["interrompu"]:
            self.voix.taire()
        if self.sauvegarde:
            self.sauvegarde.demander()   # la lecture de cet échange sera gardée pour le prochain lancement

        complete = not (statistiques["interrompu"] or statistiques["coupee"])
        if actions_demandees and texte.strip():
            # actions demandées par le modèle, seulement si le message de l'utilisateur les demande vraiment ;
            # tant que des résultats du web sont dans sa mémoire, une page a pu les lui souffler : on demande
            contexte_web = any(message.get("web") for message in self.historique)
            comptes_rendus, affiches, ecartees = [], [], []
            for numero, contenu_action in enumerate(actions_demandees):
                action = actions.analyser(contenu_action)
                if (not (reglages.ACTIONS_MAC and complete) or not action
                        or numero >= reglages.ACTIONS_MAX_PAR_REPONSE or not actions.est_demandee(action, saisie)):
                    ecartees.append(contenu_action)
                    continue
                site_non_cite = action.nom == "ouvrir_site" and not web.adresse_citee(action.argument(0), saisie)
                resultat = self.executer_action(action, confirmer=contexte_web or site_non_cite)
                self.annoncer(resultat)
                comptes_rendus.append(compte_rendu(action, resultat))
                if resultat.note != "annulée par l'utilisateur":
                    affiches.append(resultat.message if resultat.reussie else "⚠ " + resultat.message)
            dernier = self.historique[-1]
            dernier["content"] = retirer_actions(dernier["content"], ecartees) or dernier["content"]
            if reponse_avant_recherche is not None and reponse_avant_recherche is not dernier:
                reponse_avant_recherche["content"] = (retirer_actions(reponse_avant_recherche["content"], ecartees)
                                                      or reponse_avant_recherche["content"])
            if comptes_rendus:
                # le modèle saura ce qui s'est vraiment passé, au début du prochain message
                dernier["resultats"] = comptes_rendus
                dernier["affichage"] = "\n\n".join(filter(None, [dernier.get("affichage")] + affiches))

        if reglages.APPRENTISSAGE_AUTO and complete:
            # réponse arrêtée ou coupée : la dernière information est peut-être incomplète, on ne propose rien
            faits = [nettoyer_fait(fait) for fait in faits]
            faits = [fait for fait in faits
                     if fait and fait_vient_de_l_utilisateur(fait, saisie, self.cerveau.prenom())]
            if self.proposer_faits(faits):
                self.consigne_en_retard = True
        self.sauver_conversation()
        self.envoyer_conversations()

    def proposer_faits(self, faits):
        """Demande confirmation pour chaque information repérée par le modèle.
        Renvoie True si le cerveau a changé."""
        cerveau = self.cerveau
        a_change = False
        aide = "o : oui  ·  n : non  ·  ou écris ta version" if cerveau.tutoie() \
            else "o : oui  ·  n : non  ·  ou écrivez votre version"
        nouveaux = [fait for fait in faits if not cerveau.deja_connu(fait)]
        for fait in nouveaux[:reglages.FAITS_MAX_PAR_REPONSE]:
            reponse = self.interface.demander(
                "Je range ça dans mon cerveau ?", choix=[("Oui", "o"), ("Non", "n")], aide=aide, extrait=fait)
            decision, correction = interpreter_confirmation(reponse or "")
            if decision == "non":
                self.interface.info("D'accord, je n'enregistre rien.")
                continue
            texte = correction if decision == "corrige" else fait
            if cerveau.deja_connu(texte):
                self.interface.dire("Je le savais déjà.")
                continue
            cerveau.ajouter_souvenir(texte, source="conversation")
            if self.cerveau_trop_gros():
                cerveau.souvenirs.pop()
                self.interface.erreur("Mon cerveau est plein : fais de la place avec /cerveau oublie, puis utilise /cerveau ajoute.")
                continue
            if self.enregistrer_cerveau():
                self.interface.dire("C'est rangé.")
                a_change = True
            else:
                cerveau.souvenirs.pop()
        return a_change

    # --- commandes ---

    def fiche_cerveau(self):
        cerveau = self.cerveau
        return {
            "vide": cerveau.est_vide(),
            "lignes": cerveau.lignes_affichage(),
            "souvenirs": [souvenir["texte"] for souvenir in cerveau.souvenirs],
            "taille": self.tokens(cerveau.texte_pour_consigne()),
            "limite": self.limite_cerveau,
            "chemin": cerveau.chemin,
        }

    # --- commandes du cerveau ---

    def cerveau_a_change(self, message):
        """Enregistre, met la consigne à jour (relue en arrière-plan) et confirme."""
        if self.enregistrer_cerveau():
            self.rafraichir_consigne()
            self.prechauffer()
            self.interface.dire(message)
            return True
        return False

    def commande_cerveau(self, argument):
        """/cerveau [voir | ajoute | modifie | oublie | vide | questions | aide] …"""
        cerveau = self.cerveau
        interface = self.interface
        mot, _, reste = argument.strip().partition(" ")
        action = sous_commande_cerveau(mot) if mot else "voir"
        reste = reste.strip()
        if action is None:
            interface.erreur(f"Je ne connais pas « /cerveau {mot} ». Tape /cerveau aide.")
            return

        if action == "voir":
            interface.afficher_cerveau(self.fiche_cerveau())

        elif action == "aide":
            interface.afficher_aide(LIGNES_AIDE_CERVEAU)

        elif action == "ajoute":
            if not reste:
                interface.erreur("Écris ce qu'il faut retenir : /cerveau ajoute j'ai un chat qui s'appelle Filou")
                return
            cle, separateur, valeur = reste.partition(":") if ":" in reste else reste.partition("=")
            champ = trouver_champ(cle) if separateur and valeur.strip() else None
            if champ:
                ancienne = cerveau.utilisateur.get(champ)
                rangee = cerveau.definir(champ, valeur)
                if ancienne == rangee:
                    interface.dire("Je le savais déjà.")
                    return
                self.cerveau_a_change(f"C'est rangé : {LIBELLES[champ]} → {cerveau.valeur_affichee(champ)}")
                return
            texte = f"{cle.strip()[:1].upper()}{cle.strip()[1:]} : {valeur.strip()}" if separateur and valeur.strip() \
                else reste
            if cerveau.deja_connu(texte):
                interface.dire("Je le savais déjà.")
                return
            cerveau.ajouter_souvenir(texte)
            if self.cerveau_trop_gros():
                cerveau.souvenirs.pop()
                interface.erreur("Mon cerveau est plein : fais de la place avec /cerveau oublie avant d'ajouter autre chose.")
                return
            if not self.cerveau_a_change(f"C'est retenu (souvenir n° {len(cerveau.souvenirs)}) : « {texte} »"):
                cerveau.souvenirs.pop()

        elif action == "modifie":
            numero, _, texte = reste.partition(" ")
            if numero.isdigit():
                texte = texte.strip(" :")
                if not texte:
                    interface.erreur("Écris le nouveau texte : /cerveau modifie 2 j'ai deux chats")
                    return
                ancien = cerveau.remplacer_souvenir(int(numero), texte)
                if ancien is None:
                    interface.erreur(f"Pas de souvenir n° {numero}. Tape /cerveau pour voir la liste.")
                    return
                self.cerveau_a_change(f"Souvenir n° {numero} modifié : « {texte} » (avant : « {ancien} »)")
                return
            champ, valeur = self.lire_champ_et_valeur(reste)
            if not champ:
                interface.erreur("Quelle info ? Par exemple : /cerveau modifie ville Lyon  ·  "
                                 "infos possibles : prénom, relation, activité, ville, passions, réponses  ·  "
                                 "pour un souvenir : /cerveau modifie 2 nouveau texte")
                return
            if not valeur:
                interface.erreur(f"Écris la nouvelle valeur : /cerveau modifie {LIBELLES[champ].lower()} …")
                return
            cerveau.definir(champ, valeur)
            self.cerveau_a_change(f"C'est modifié : {LIBELLES[champ]} → {cerveau.valeur_affichee(champ)}")

        elif action == "oublie":
            if not reste:
                interface.erreur("Quoi donc ? /cerveau oublie 2 (numéro du souvenir), /cerveau oublie ville, "
                                 "ou /cerveau oublie garage (un mot du souvenir)")
                return
            if forme_nom(reste) == "tout":
                self.commande_cerveau("vide")
                return
            numeros = reste.replace(",", " ").split()
            if all(n.isdigit() for n in numeros):
                absents = [n for n in numeros if not 1 <= int(n) <= len(cerveau.souvenirs)]
                if absents:
                    interface.erreur(f"Pas de souvenir n° {', '.join(absents)}. Tape /cerveau pour voir la liste.")
                    return
                retires = [cerveau.oublier_souvenir(int(n)) for n in sorted(set(numeros), key=int, reverse=True)]
                self.cerveau_a_change("C'est oublié : " + " ; ".join(f"« {t} »" for t in reversed(retires)))
                return
            champ = trouver_champ(reste)
            if not champ:   # « oublie villages » : la valeur d'une info de la fiche
                champ = next((c for c, v in cerveau.utilisateur.items() if forme_nom(v) == forme_nom(reste)), None)
            if champ:
                if champ not in cerveau.utilisateur:
                    interface.dire(f"Je ne connaissais pas ton info « {LIBELLES[champ]} ».")
                    return
                ancienne = cerveau.oublier_champ(champ)
                self.cerveau_a_change(f"C'est oublié : {LIBELLES[champ]} (« {ancienne} »)")
                return
            trouves = cerveau.chercher_souvenirs(reste)
            if not trouves:
                interface.erreur(f"Aucun souvenir ne contient « {reste} ». Tape /cerveau pour voir la liste.")
            elif len(trouves) > 1:
                interface.erreur("Plusieurs souvenirs correspondent : "
                                 + "  ·  ".join(f"{n}. {t}" for n, t in trouves)
                                 + f"  →  précise le numéro : /cerveau oublie {trouves[0][0]}")
            else:
                numero, texte = trouves[0]
                cerveau.oublier_souvenir(numero)
                self.cerveau_a_change(f"C'est oublié : « {texte} »")

        elif action == "vide":
            if cerveau.est_vide():
                interface.dire("Mon cerveau est déjà vide.")
                return
            reponse = interface.demander("J'efface tout mon cerveau ? Je ne saurai plus rien de toi.",
                                         choix=[("Oui, tout effacer", "o"), ("Non", "n")])
            if interpreter_confirmation(reponse or "")[0] != "oui":
                interface.info("D'accord, je garde tout.")
                return
            sauvegarde_utilisateur, sauvegarde_souvenirs = dict(cerveau.utilisateur), list(cerveau.souvenirs)
            cerveau.vider()
            if not self.cerveau_a_change("Mon cerveau est vide. Tape /cerveau questions pour faire connaissance "
                                         "(sinon je te les poserai au prochain lancement)."):
                cerveau.utilisateur, cerveau.souvenirs = sauvegarde_utilisateur, sauvegarde_souvenirs

        elif action == "questions":
            if interface.astuces_clavier:
                interface.info("Entrée : garder la réponse actuelle  ·  - : l'effacer  ·  /plus-tard : arrêter là")
            if questionnaire(cerveau, self.poser_question_cerveau, interface.dire, modification=True):
                self.cerveau_a_change("Mon cerveau est à jour.")
            else:
                interface.dire("Rien n'a changé.")

    @staticmethod
    def lire_champ_et_valeur(texte):
        """« ville : Lyon », « ville Lyon », « lieu de vie Lyon » → ("lieu", "Lyon")."""
        if ":" in texte or "=" in texte:
            cle, _, valeur = texte.partition(":") if ":" in texte else texte.partition("=")
            return trouver_champ(cle), valeur.strip()
        mots = texte.split()
        for longueur in (4, 3, 2, 1):   # le nom de l'info peut faire plusieurs mots
            if len(mots) >= longueur:
                champ = trouver_champ(" ".join(mots[:longueur]))
                if champ:
                    return champ, " ".join(mots[longueur:]).strip()
        return None, ""

    def envoyer_parametres(self):
        """Tient le panneau Paramètres de l'application à jour."""
        synthese = self.voix.synthese
        self.interface_brute.parametres(self.parametres.pour_application(
            [{cle: fiche[cle] for cle in ("id", "nom", "libelle", "langue", "licence")}
             for fiche in self.voix.voix_installees()],
            {"etat": synthese.etat(), "message": synthese.message, "erreur": synthese.erreur_installation,
             "dossier": synthese.dossier, "choisie": self.voix.voix_choisie() or "",
             "principale": module_voix.VOIX_PRINCIPALE},
            self.etat_ecoute(),
            demarrage.etat(self.parametres["demarrage_discret"])
            if demarrage.SUR_MAC and not demarrage.GERE_PAR_APPLICATION else ""))

    def etat_ecoute(self):
        ecoute, choix = self.ecoute, self.parametres["ecoute_modele"]
        return {"etat": ecoute.etat(choix), "message": ecoute.message, "erreur": ecoute.erreur_installation,
                "modele": choix, "moteur_installe": ecoute.moteur_installe(),
                "modeles": [[cle, info["nom"], info["taille"] // 1_000_000, ecoute.modele_installe(cle)]
                            for cle, info in ecoute.modeles.items()]}

    def appliquer_effets(self, cle, valeur):
        """Ce qu'un changement de paramètre du système implique tout de suite."""
        if cle in ("recherche_web", "actions_mac", "apprentissage_auto"):
            # ce qu'il sait faire est écrit dans sa consigne : il la relit en arrière-plan
            self.rafraichir_consigne()
            self.prechauffer()
        elif cle == "longueur_reponses":
            self.budget = reglages.TAILLE_CONTEXTE - reglages.TOKENS_REPONSE_MAX - reglages.MARGE_SECURITE
            self.limite_cerveau = self.budget // 2
        elif cle in ("garder_conversation", "memoire_sur_disque"):
            if cle == "garder_conversation":
                if valeur:
                    self.sauver_conversation()
                else:
                    # la conversation ouverte n'est plus gardée : son fichier est effacé ; les autres restent
                    # dans la liste (chacune s'efface à part, avec confirmation)
                    if self.archive:
                        self.archive.effacer(self.conversation.ident)
                    if self.chemin_conversation and os.path.exists(self.chemin_conversation):
                        try:
                            os.remove(self.chemin_conversation)   # celle d'avant la 0.2
                        except OSError:
                            pass
                self.envoyer_conversations()
            if self.sauvegarde:
                self.sauvegarde.actif = memoire_active()
                if self.sauvegarde.actif:
                    self.sauvegarde.demander()
                else:
                    self.sauvegarde.oublier()   # le fichier contient la conversation : on l'efface
        elif cle == "voix_active":
            if valeur:
                self.verifier_voix()          # prévient si aucune voix française n'est disponible
            else:
                self.voix.taire()
                self.voix.arreter_moteur()
        elif cle == "voix_nom":
            self.voix.preparer()
        elif cle == "ecoute_modele":
            # whisper.cpp déjà là, modèle pas encore téléchargé : on le télécharge tout de suite
            if self.ecoute.moteur_installe() and not self.ecoute.modele_installe(valeur):
                self.installer_ecoute()
        elif cle in ("demarrage_session", "demarrage_discret"):
            self.appliquer_demarrage(annoncer=True)

    def changer_parametre(self, cle, valeur, annoncer=True):
        """Change un paramètre, l'enregistre et l'applique. Renvoie True si c'est fait."""
        if cle == "voix_nom" and str(valeur or "").strip():
            fiche = self.voix.synthese.chercher(str(valeur))   # « amelie » → « Amélie »
            if not fiche:
                self.interface.erreur(f"Je n'ai pas de voix « {valeur} ». Tape /voix liste.")
                return False
            valeur = fiche["id"]
        try:
            ok, resultat = self.parametres.definir(cle, valeur)
        except OSError as erreur:
            self.interface.erreur(f"Impossible d'enregistrer les paramètres : {erreur}")
            return False
        if not ok:
            self.interface.erreur(f"Paramètre refusé : {resultat}.")
            return False
        if cle == "briefing_ville":
            self.parametres.etat.pop("meteo_lieu", None)
        self.appliquer_effets(cle, resultat)
        if annoncer:
            affiche = {True: "oui", False: "non"}.get(resultat, resultat) if isinstance(resultat, bool) else resultat
            self.interface.dire(f"C'est réglé : {cle.replace('_', ' ')} → {str(affiche).replace('.', ',') if isinstance(affiche, float) else (affiche or '(vide)')}.")
        self.envoyer_parametres()
        return True

    def commande_reglages(self, argument):
        """/paramètres : tout voir ; /paramètres briefing quotidien : changer (alias : /réglages)."""
        if not argument:
            lignes = [f"- {nom} : {valeur}  ({explication})" for nom, valeur, explication
                      in self.parametres.lignes_affichage()]
            self.interface_brute.dire("Mes paramètres :\n" + "\n".join(lignes)
                                      + "\nPour changer : /paramètres nom valeur, par exemple /paramètres briefing "
                                        "quotidien, /paramètres web non, /paramètres créativité 0,3. Dans "
                                        "l'application : la roue dentée en haut à droite "
                                        f"({plateforme.PROFIL.touche_parametres}).")
            return
        mots = argument.split()
        for longueur in (3, 2, 1):   # le nom du réglage peut faire plusieurs mots (« nom de voix »)
            cle = cle_depuis_nom(" ".join(mots[:longueur])) if len(mots) > longueur else None
            if cle:
                self.changer_parametre(cle, " ".join(mots[longueur:]))
                return
        self.interface.erreur("Je ne connais pas ce paramètre (ou il manque la valeur). Tape /paramètres pour voir la liste.")

    def commande_voix(self, argument):
        """/voix (on/off), /voix liste, /voix test, /voix thomas, /voix auto, /voix plus."""
        mot = forme_nom(argument)
        if mot in ("plus", "ajouter", "ajoute", "add", "installer", "installe", "telecharger", "autres", "dossier"):
            self.ouvrir_reglages_voix()
            return
        if not mot:
            self.changer_parametre("voix_active", not self.parametres["voix_active"], annoncer=False)
        elif mot in ("on", "oui", "active", "off", "non", "coupe", "desactive"):
            self.changer_parametre("voix_active", mot in ("on", "oui", "active"), annoncer=False)
        elif mot in ("liste", "list", "voix"):
            self.lister_voix()
            return
        elif mot in ("test", "essai", "essaie"):
            if self.voix.disponible():
                self.voix.essayer()
            else:
                self.interface.erreur(self.explication_voix_absente())
            return
        elif mot in ("auto", "automatique", "defaut", "principale"):
            self.changer_parametre("voix_nom", "", annoncer=False)
        else:
            fiche = self.voix.synthese.chercher(argument)
            if not fiche:
                self.interface.erreur(f"Je n'ai pas de voix « {argument} ». Tape /voix liste (et /voix plus pour "
                                      "en avoir d'autres).")
                return
            self.changer_parametre("voix_nom", fiche["id"], annoncer=False)
            self.changer_parametre("voix_active", True, annoncer=False)
        self.annoncer_etat_voix()

    def annoncer_etat_voix(self):
        if not self.parametres["voix_active"]:
            self.interface.info("Voix coupée. /voix pour la remettre.")
        elif self.voix.disponible():
            self.interface.dire(f"Voix activée : {self.voix.nom_voix_choisie()}. /voix off pour la couper.")
        else:
            self.interface.erreur(self.explication_voix_absente())

    def explication_voix_absente(self):
        if not self.voix.synthese.moteur_installe():
            return f"Je ne parle qu'avec les {plateforme.VOIX_SYSTEME} : ici, la commande say est introuvable."
        return (f"Je ne trouve aucune voix française sur {plateforme.CE_MACHINE}. Ajoutes-en une : "
                + module_voix.OU_TROUVER_VOIX + ".")

    def verifier_voix(self):
        """Voix active : prévient si aucune voix française n'est disponible."""
        if self.parametres["voix_active"] and not self.voix.disponible():
            self.interface.info(self.explication_voix_absente())

    def lister_voix(self):
        fiches = self.voix.voix_installees()
        if not fiches:
            self.interface.info(self.explication_voix_absente())
            return
        choisie = self.voix.voix_choisie()
        lignes = [f"- {fiche['libelle']} — /voix {forme_nom(fiche['nom']) or fiche['id']}"
                  f"{'  ← utilisée' if fiche['id'] == choisie else ''}" for fiche in fiches]
        self.interface_brute.dire(f"Mes voix (celles de {plateforme.SYSTEME}, {plateforme.SUR_TA_MACHINE}) :\n"
                                  + "\n".join(lignes)
                                  + "\nD'autres voix, plus naturelles (« améliorées », « premium ») : "
                                  + module_voix.OU_TROUVER_VOIX + ". /voix plus ouvre ces réglages.")

    def ouvrir_reglages_voix(self):
        """Les voix se téléchargent dans les réglages de macOS : on les ouvre."""
        if actions.SUR_MAC or actions.SYSTEME:
            actions.ouvrir(module_voix.REGLAGES_VOIX)
        self.interface.info("Pour d'autres voix : " + module_voix.OU_TROUVER_VOIX + ". Elles apparaissent ensuite "
                            "dans /voix liste (et Paramètres ▸ Voix).")

    # --- écoute : le micro de l'application, transcrit sur le Mac par whisper.cpp ---

    def explication_ecoute_absente(self):
        ecoute = self.ecoute
        if ecoute.erreur_installation:
            return (f"Mon écoute n'est pas installée : {ecoute.erreur_installation}. Vérifie la connexion Internet "
                    "puis tape /écoute installer (le détail est dans ecoute/compilation.log).")
        if not ecoute.installation_possible():
            return "Mon écoute locale (whisper.cpp) ne s'installe pas encore sur ce système."
        morceaux, taille = ecoute.a_telecharger(self.parametres["ecoute_modele"])
        return (f"Mon écoute locale n'est pas encore installée ({' et '.join(morceaux)}, environ {taille} Mo) : "
                "/écoute installer, ou le bouton du micro dans l'application.")

    def installer_ecoute(self):
        """Compile whisper.cpp et télécharge le modèle choisi, en arrière-plan ; prévient quand c'est prêt."""
        ecoute, choix = self.ecoute, self.parametres["ecoute_modele"]
        if ecoute.disponible(choix):
            self.interface.info("Mon écoute locale est déjà installée : micro à gauche du champ de saisie "
                                f"({plateforme.PROFIL.touche_micro}).")
            self.envoyer_parametres()
            return
        if not ecoute.installation_possible():
            self.interface.erreur(self.explication_ecoute_absente())
            return
        if ecoute.installation_en_cours:
            self.interface.info("Installation de mon écoute déjà en cours : je te préviens dès qu'elle est prête.")
            return
        morceaux, taille = ecoute.a_telecharger(choix)
        duree = "  La compilation prend 5 à 15 minutes, une seule fois : les réponses seront plus lentes " \
                "pendant ce temps." if not ecoute.moteur_installe() else ""
        self.interface.info(f"J'installe mon écoute locale ({' et '.join(morceaux)}, environ {taille} Mo) : "
                            f"rien ne passera par Apple.{duree} Je te préviens dès qu'elle est prête.")
        ecoute.installer(choix, rapporter=self.interface_brute.annonce, fini=self._ecoute_installee)
        self.envoyer_parametres()

    def _ecoute_installee(self):
        """Fin de l'installation de l'écoute (fil d'installation)."""
        ecoute = self.ecoute
        if ecoute.erreur_installation or not ecoute.disponible(self.parametres["ecoute_modele"]):
            self.interface_brute.annonce("Installation de mon écoute impossible : "
                                         + (ecoute.erreur_installation or "raison inconnue")
                                         + ". Tape /écoute installer pour réessayer.", erreur=True)
        else:
            self.interface_brute.annonce(f"✓ Mon écoute est prête, 100 % {plateforme.SUR_TA_MACHINE} : micro à "
                                         f"gauche du champ de saisie ({plateforme.PROFIL.touche_micro}), parle puis "
                                         "fais une petite pause.")
        self.envoyer_parametres()

    def transcrire(self, fichier, apercu=False, ident=None):
        """Message « transcrire » de l'application : transcription en arrière-plan, résultat par l'interface.
        apercu : texte provisoire pendant qu'on parle encore (abandonné si whisper est occupé)."""
        choix = self.parametres["ecoute_modele"]

        def travailler():
            try:
                resultat = self.ecoute.transcrire(fichier, choix, apercu=apercu)
            except Exception as erreur:   # jamais d'exception perdue dans un fil
                resultat = {"ok": False, "texte": "", "duree": 0.0, "duree_son": 0.0,
                            "erreur": f"{type(erreur).__name__} : {erreur}"}
            if resultat.get("erreur") == "a_installer":
                resultat["explication"] = self.explication_ecoute_absente()
            resultat.update(fichier=fichier, apercu=bool(apercu), id=ident)
            self.interface_brute.transcription(resultat)

        threading.Thread(target=travailler, name="ecoute-transcription", daemon=True).start()

    def commande_ecoute(self, argument):
        """/écoute : état ; /écoute installer ; /écoute précis | rapide ; /écoute fichier.wav."""
        mot = forme_nom(argument)
        chemin = os.path.expanduser(argument.strip().strip('"').strip("'").replace("\\ ", " "))
        if mot in ("installer", "installe", "installation", "install"):
            self.installer_ecoute()
            return
        if mot in ("precis", "precise", "rapide", "small", "base"):
            self.changer_parametre("ecoute_modele", mot)
            return
        if chemin.lower().endswith(".wav"):
            if not os.path.isfile(chemin):
                self.interface.erreur(f"Fichier introuvable : {chemin}")
                return
            resultat = self.ecoute.transcrire(chemin, self.parametres["ecoute_modele"])
            if resultat["erreur"] == "a_installer":
                self.interface.erreur(self.explication_ecoute_absente())
            elif not resultat["ok"]:
                self.interface.erreur("Transcription impossible : " + resultat["erreur"])
            else:
                self.interface_brute.dire(f"J'ai entendu : « {resultat['texte'] or '(rien)'} »")
                self.interface.info(f"{resultat['duree_son']:.1f} s de son, transcrites en "
                                    f"{resultat['duree']:.1f} s".replace(".", ","))
            return
        if mot:
            self.interface.erreur("Je ne connais pas cette option : /écoute, /écoute installer, /écoute précis, "
                                  "/écoute rapide ou /écoute fichier.wav.")
            return
        ecoute, choix = self.ecoute, self.parametres["ecoute_modele"]
        if ecoute.installation_en_cours:
            self.interface.info("Installation de mon écoute en cours : " + (ecoute.message or "…"))
        elif ecoute.disponible(choix):
            self.interface.info(f"Écoute locale prête (whisper.cpp, modèle {ecoute.modeles[choix]['nom']}) : micro "
                                f"de l'application, {plateforme.PROFIL.touche_micro}. Autre modèle : /écoute précis "
                                "ou /écoute rapide.")
        else:
            self.interface.info(self.explication_ecoute_absente())

    # --- démarrage avec la session macOS ---

    def verifier_demarrage(self):
        """Au lancement : la fiche d'ouverture de session suit le dossier (s'il a été déplacé).
        Dans l'application, c'est elle qui gère l'ouverture avec la session (macOS : éléments de connexion)."""
        if demarrage.GERE_PAR_APPLICATION:
            return
        if self.parametres["demarrage_session"] and demarrage.SUR_MAC \
                and demarrage.etat(self.parametres["demarrage_discret"]) != "actif":
            self.appliquer_demarrage(annoncer=False)
            self.envoyer_parametres()

    def appliquer_demarrage(self, annoncer=True):
        actif, discret = self.parametres["demarrage_session"], self.parametres["demarrage_discret"]
        if demarrage.GERE_PAR_APPLICATION:
            # l'application voit le paramètre changer et s'inscrit (ou se retire) auprès de macOS
            if annoncer:
                self.interface.info(demarrage.message_actif(discret) if actif
                                    else "O.V.E.R. ne s'ouvrira plus à l'ouverture de ta session.")
            return
        if not demarrage.SUR_MAC:
            if actif and annoncer:
                self.interface.erreur("L'ouverture avec la session ne marche pas encore sur ce système.")
            return
        ok, message = demarrage.appliquer(actif, discret)
        if not ok:
            if actif:
                self.parametres.definir("demarrage_session", False)   # le réglage suit la réalité
            self.interface.erreur(message)
        elif annoncer:
            self.interface.info(message)

    def commande_demarrage(self, argument):
        """/démarrage : état ; /démarrage oui | non | discret | fenêtre."""
        mot = forme_nom(argument)
        if mot in ("oui", "on", "active", "activer"):
            self.changer_parametre("demarrage_session", True, annoncer=False)
        elif mot in ("non", "off", "desactive", "desactiver"):
            self.changer_parametre("demarrage_session", False, annoncer=False)
        elif mot in ("discret", "cache", "sans fenetre"):
            self.parametres.definir("demarrage_session", True)
            self.changer_parametre("demarrage_discret", True, annoncer=False)
        elif mot in ("fenetre", "avec fenetre", "visible"):
            self.parametres.definir("demarrage_session", True)
            self.changer_parametre("demarrage_discret", False, annoncer=False)
        elif mot:
            self.interface.erreur("/démarrage oui, non, discret (sans fenêtre) ou fenêtre.")
        else:
            p = self.parametres
            if not p["demarrage_session"]:
                self.interface.info("O.V.E.R. ne s'ouvre pas avec ta session. /démarrage oui pour l'activer "
                                    "(/démarrage discret : sans fenêtre).")
            else:
                self.interface.info(demarrage.message_actif(p["demarrage_discret"])
                                    + " /démarrage non pour l'arrêter.")
            self.interface.info("Arrière-plan (fenêtre fermée, O.V.E.R. reste prêt dans la barre des menus) : "
                                + ("oui" if p["arriere_plan"] else "non")
                                + ". /paramètres arrière-plan oui ou non.")

    def fiche_complete(self):
        """Le cerveau entier, pour le panneau Paramètres : toutes les infos (même vides) et les souvenirs."""
        cerveau = self.cerveau
        return {
            "champs": [[cle, LIBELLES[cle], cerveau.utilisateur.get(cle, "")] for cle, _, _ in QUESTIONS],
            "souvenirs": [souvenir["texte"] for souvenir in cerveau.souvenirs],
            "taille": self.tokens(cerveau.texte_pour_consigne()),
            "limite": self.limite_cerveau,
        }

    def traiter_message_application(self, commande):
        """Messages du panneau Paramètres de l'application (hors conversation). Renvoie True si traité."""
        genre = commande.get("type")
        cerveau = self.cerveau
        if genre == "taire":
            self.voix.taire()
        elif genre == "voix_essai":
            if self.voix.disponible():
                self.voix.essayer()
            else:
                self.voix.synthese.message = self.explication_voix_absente()
                self.envoyer_parametres()
        elif genre == "transcrire":
            self.transcrire(str(commande.get("fichier") or ""), apercu=bool(commande.get("apercu")),
                            ident=commande.get("id"))
        elif genre == "ecoute_installer":
            self.installer_ecoute()
        elif genre == "lire_parametres":
            self.envoyer_parametres()
        elif genre == "reglage":
            cle = str(commande.get("cle", ""))
            if cle in self.parametres.valeurs:
                self.changer_parametre(cle, commande.get("valeur"), annoncer=False)
        elif genre == "lire_cerveau":
            self.interface_brute.fiche_cerveau(self.fiche_complete())
        elif isinstance(genre, str) and genre.startswith("conversation"):
            self.message_conversations(genre, commande)
        elif isinstance(genre, str) and genre.startswith("tache"):
            self.message_taches(genre, commande)
        elif genre == "tic":
            self.tic()
        elif genre == "cerveau":
            action = commande.get("action")
            texte = " ".join(str(commande.get("texte") or "")[:2000].split())
            numero = commande.get("numero")
            if isinstance(numero, bool) or not isinstance(numero, int):
                numero = None   # en Python, true vaut 1 : un booléen ne désigne pas le souvenir n° 1
            avant_utilisateur = dict(cerveau.utilisateur)
            avant_souvenirs = [dict(souvenir) for souvenir in cerveau.souvenirs]
            if action == "definir" and commande.get("champ") in LIBELLES:
                if texte:
                    cerveau.definir(commande["champ"], texte)
                else:
                    cerveau.oublier_champ(commande["champ"])
            elif action == "ajouter" and texte and not cerveau.deja_connu(texte):
                cerveau.ajouter_souvenir(texte)
            elif action == "modifier_souvenir" and numero is not None and texte:
                cerveau.remplacer_souvenir(numero, texte)
            elif action == "oublier_souvenir" and numero is not None:
                cerveau.oublier_souvenir(numero)
            elif action == "vider":
                cerveau.vider()
            if cerveau.utilisateur != avant_utilisateur or cerveau.souvenirs != avant_souvenirs:
                if self.cerveau_trop_gros():
                    cerveau.utilisateur, cerveau.souvenirs = avant_utilisateur, avant_souvenirs
                    self.interface_brute.erreur("Mon cerveau est plein : retire d'abord un souvenir.")
                elif self.enregistrer_cerveau():
                    self.rafraichir_consigne()
                    self.prechauffer()
                else:
                    cerveau.utilisateur, cerveau.souvenirs = avant_utilisateur, avant_souvenirs
            self.interface_brute.fiche_cerveau(self.fiche_complete())
        else:
            return False
        return True

    # --- tâches (taches.py) ---

    def enregistrer_taches(self):
        try:
            self.taches.sauvegarder()
            return True
        except OSError as erreur:
            self.interface_brute.erreur(f"Impossible d'enregistrer tes tâches : {erreur}")
            return False

    def envoyer_taches(self):
        self.interface_brute.taches(self.taches.pour_application())

    def ajouter_tache(self, texte, avec_date=True):
        """Ajoute une tâche à partir d'une phrase (« relancer le devis Dupont vendredi à 14h »).
        Renvoie (tâche, erreur)."""
        echeance, avec_heure, propre = (module_taches.lire_echeance(texte) if avec_date
                                        else (None, False, module_taches.nettoyer_texte(texte)))
        if not propre:
            return None, "Il me faut ce qu'il y a à faire : « note que je dois relancer le devis vendredi »."
        if echeance is not None and echeance < datetime.datetime.now() - datetime.timedelta(minutes=1) and avec_heure:
            return None, f"Cette heure est déjà passée ({echeance.hour}:{echeance.minute:02d})."
        with self._verrou_taches:
            tache = self.taches.ajouter(propre, echeance, avec_heure)
            if tache is None:
                return None, "Ta liste est pleine : coche ou supprime des tâches d'abord."
            ok = self.enregistrer_taches()
        self.envoyer_taches()
        return (tache, "") if ok else (None, "La tâche n'a pas pu être enregistrée.")

    def texte_tache_ajoutee(self, tache):
        quand = tache.quand()
        relance = " Je te relancerai à l'heure dite." if tache.avec_heure and self.parametres["rappel_taches"] else ""
        return f"C'est noté : « {tache.texte} »{' pour ' + quand if quand else ''}.{relance}"

    def texte_liste_taches(self):
        liste = self.taches.numerotees()
        if not liste:
            return "Ta liste de tâches est vide. Ajoute-en une : « note que je dois relancer le devis vendredi »."
        maintenant = datetime.datetime.now()
        lignes = ["**Tes tâches**"]
        for numero, tache in enumerate(liste, 1):
            if tache.faite:
                lignes.append(f"{numero}. ~~{tache.texte}~~ (faite)")
                continue
            quand = tache.quand(maintenant)
            retard = " — **en retard**" if tache.en_retard(maintenant) else ""
            lignes.append(f"{numero}. {tache.texte}{' — ' + quand if quand else ''}{retard}")
        lignes.append("\n_/fait n · /tâche reporte n lundi · /tâche supprime n · /tâche ajoute …_")
        return "\n".join(lignes)

    def annoncer_taches_du_jour(self, forcer=False):
        """Le point des tâches du jour (une fois par jour), s'il y a quelque chose à dire."""
        if not self.parametres["rappel_taches"]:
            return
        aujourdhui = datetime.date.today().isoformat()
        if not forcer and self.parametres.etat.get("taches_annoncees_le") == aujourdhui:
            return
        resume = module_taches.resume_du_jour(self.taches)
        if not resume:
            return
        self.parametres.etat["taches_annoncees_le"] = aujourdhui
        try:
            self.parametres.sauvegarder()
        except OSError:
            pass
        self.interface.info(resume + "  ·  /tâches pour la liste")
        self.notes_en_attente.append("point des tâches déjà affiché, ne le répète pas : " + resume)

    def demarrer_surveillance_taches(self):
        """Un fil vérifie les échéances : à l'heure dite, une alerte et une notification (si O.V.E.R. est ouvert)."""
        if self._surveillance_taches:
            return
        self._surveillance_taches = True

        def surveiller():
            while self._surveillance_taches:
                time.sleep(reglages.DELAI_SURVEILLANCE_TACHES)
                self.relancer_taches_echues()

        threading.Thread(target=surveiller, name="taches", daemon=True).start()

    def relancer_taches_echues(self, maintenant=None):
        if not self.parametres["rappel_taches"]:
            return []
        with self._verrou_taches:
            echues = self.taches.a_relancer(maintenant)
            if echues:
                self.enregistrer_taches()
        for tache in echues:
            texte = f"Tâche à faire maintenant : {tache.texte}"
            actions.notifier("O.V.E.R.", texte)
            self.interface.alerte(texte)
        if echues:
            self.envoyer_taches()
        return echues

    def reponse_qui_suis_je(self, saisie):
        """« Je suis qui ? » sans prénom dans le cerveau : la vérité, sans le modèle. Renvoie True si traité."""
        if not MOTIF_QUI_SUIS_JE.match(saisie.strip()) or self.cerveau.prenom():
            return False
        vous = self.cerveau.utilisateur.get("adresse") == "vous"
        if self.cerveau.est_vide():
            message = ("Je ne sais pas encore qui vous êtes : mon cerveau est vide, je ne connais même pas votre "
                       "prénom. Dites-le-moi si vous voulez que je le retienne." if vous else
                       "Je ne sais pas encore qui tu es : mon cerveau est vide, je ne connais même pas ton prénom. "
                       "Dis-le-moi si tu veux que je le retienne.")
        else:
            message = ("Je ne connais pas encore votre prénom (ce que je sais de vous : /cerveau). Dites-le-moi si "
                       "vous voulez que je le retienne." if vous else
                       "Je ne connais pas encore ton prénom (ce que je sais de toi : /cerveau). Dis-le-moi si tu "
                       "veux que je le retienne.")
        self.interface.dire(message)
        self.historique.append({"role": "user", "content": saisie, "affichage": saisie})
        self.historique.append({"role": "assistant", "content": message, "affichage": message})
        self.sauver_conversation()
        self.envoyer_conversations()
        return True

    def phrase_de_taches(self, saisie):
        """« Note que je dois… », « mes tâches », « la tâche 2 est faite », « c'est fait : … » : traité sans le modèle.
        Renvoie True si la phrase a été traitée."""
        texte = saisie.strip()
        trouve = MOTIF_TACHE_AJOUT.match(texte) or MOTIF_TACHE_AJOUT_FIN.match(texte)
        if trouve:
            tache, erreur = self.ajouter_tache(trouve.group("texte"))
            if erreur:
                self.interface.erreur(erreur)
                return True
            message = self.texte_tache_ajoutee(tache)
            self.interface.dire(message)
            # le modèle voit l'échange comme une action qu'il aurait demandée (une phrase, la ligne [ACTION],
            # le résultat au message suivant) : il sait que la tâche existe, sans apprendre à inventer un résultat
            action = actions.Action("tache", [module_taches.echeance_en_texte(tache.echeance, tache.avec_heure).replace(
                "T", " "), tache.texte] if tache.echeance else [tache.texte])
            self.historique.append({"role": "user", "content": saisie, "affichage": saisie})
            self.historique.append({"role": "assistant", "content": f"Je l'ajoute à ta liste.\n{balise_action(action)}",
                                    "affichage": message,
                                    "resultats": [compte_rendu(action, actions.Resultat(True, message, message))]})
            self.sauver_conversation()
            self.envoyer_conversations()
            return True
        if MOTIF_TACHE_LISTE.match(texte):
            self.interface.dire(self.texte_liste_taches())
            return True
        trouve = MOTIF_TACHE_FAITE_NUMERO.match(texte)
        if trouve:
            self.commande_taches("fait " + trouve.group("n"))
            return True
        trouve = MOTIF_TACHE_FAITE_TEXTE.match(texte)
        if trouve:
            candidates = self.taches.chercher_texte(trouve.group("quoi"))
            if len(candidates) != 1:
                return False   # aucune tâche, ou plusieurs : une conversation normale (« j'ai fini mon livre »)
            tache = candidates[0]
            reponse = self.interface.demander("Je coche cette tâche ?", choix=[("Oui", "o"), ("Non", "n")],
                                              extrait=tache.texte)
            decision, _ = interpreter_confirmation(reponse or "")
            if decision == "oui":
                self.cocher_tache(tache.ident, True)
                self.interface.dire(f"Bravo, c'est coché : « {tache.texte} ».")
            else:
                self.interface.info("D'accord, je laisse la tâche telle quelle.")
            return True
        return False

    def cocher_tache(self, ident, faite=True):
        with self._verrou_taches:
            tache = self.taches.cocher(ident, faite)
            if tache:
                self.enregistrer_taches()
        if tache:
            self.envoyer_taches()
        return tache

    def commande_taches(self, argument):
        """/tâches, /tâche ajoute texte, /fait n, /tâche défait n, /tâche reporte n quand, /tâche supprime n,
        /tâche vide-faites."""
        interface = self.interface
        mot, _, reste = argument.strip().partition(" ")
        mot = forme_nom(mot)
        reste = reste.strip()
        if not mot or mot in ("liste", "voir", "toutes"):
            interface.dire(self.texte_liste_taches())
            return
        if mot in ("aide", "help"):
            interface.afficher_aide(LIGNES_AIDE_TACHES)
            return
        if mot in ("ajoute", "ajouter", "add", "nouvelle", "plus"):
            tache, erreur = self.ajouter_tache(reste)
            (interface.erreur if erreur else interface.dire)(erreur or self.texte_tache_ajoutee(tache))
            return
        if mot in ("vide", "vider", "videfaites", "vide faites", "menage"):
            with self._verrou_taches:
                faites = self.taches.faites()
                for tache in faites:
                    self.taches.supprimer(tache.ident)
                self.enregistrer_taches()
            self.envoyer_taches()
            interface.info(f"{len(faites)} tâche(s) faite(s) retirée(s) de la liste.")
            return
        numero, _, quand = reste.partition(" ")
        if mot not in ("fait", "faite", "coche", "defait", "decoche", "supprime", "supprimer", "efface", "oublie",
                       "reporte", "reporter", "deplace"):
            interface.erreur("Je ne connais pas cette commande de tâches. Tape /tâche aide.")
            return
        tache = self.taches.par_numero(int(numero)) if numero.isdigit() else None
        if tache is None:
            nombre = len(self.taches.numerotees())
            interface.erreur(f"Donne le numéro de la tâche (de 1 à {nombre}, voir /tâches)." if nombre
                             else "Ta liste de tâches est vide.")
            return
        if mot in ("fait", "faite", "coche"):
            self.cocher_tache(tache.ident, True)
            interface.dire(f"Bravo, c'est coché : « {tache.texte} ».")
        elif mot in ("defait", "decoche"):
            self.cocher_tache(tache.ident, False)
            interface.info(f"« {tache.texte} » est de nouveau à faire.")
        elif mot in ("supprime", "supprimer", "efface", "oublie"):
            with self._verrou_taches:
                self.taches.supprimer(tache.ident)
                self.enregistrer_taches()
            self.envoyer_taches()
            interface.info(f"Tâche retirée : « {tache.texte} ».")
        else:
            echeance, avec_heure, _ = module_taches.lire_echeance(quand)
            if echeance is None and forme_nom(quand) not in ("sans date", "jamais", "aucune"):
                interface.erreur("Dis quand : /tâche reporte 2 lundi (ou « demain à 14h », « le 12 », « sans date »).")
                return
            with self._verrou_taches:
                self.taches.reporter(tache.ident, echeance, avec_heure)
                self.enregistrer_taches()
            self.envoyer_taches()
            interface.info(f"« {tache.texte} » : {('reportée à ' + tache.quand()) if echeance else 'sans date'}.")

    # --- proactivité (application : un « tic » par minute) ---

    SEUIL_PLUIE = 50   # % : en dessous, pas d'alerte

    def tic(self, maintenant=None):
        """Toutes les minutes, l'application fait signe (message « tic ») : O.V.E.R. regarde s'il doit prendre
        les devants. Rien de tout ça n'est actif sans ton accord (paramètres proactif_…), et jamais pendant
        une réponse ou une question."""
        if self.occupe:
            return
        maintenant = maintenant or datetime.datetime.now()
        self.briefing_a_l_heure(maintenant)
        self.rendez_vous_proches(maintenant)
        self.pluie_du_jour(maintenant)

    def briefing_a_l_heure(self, maintenant):
        heure = self.parametres["proactif_briefing"]
        if not heure:
            return False
        aujourdhui = maintenant.date().isoformat()
        h, _, m = heure.partition(":")
        prevu = maintenant.replace(hour=int(h), minute=int(m or 0), second=0, microsecond=0)
        # dans les trois heures qui suivent (Mac en veille à l'heure dite : au réveil, pas le soir)
        if self.parametres.etat.get("briefing_auto_le") == aujourdhui or not prevu <= maintenant < prevu + \
                datetime.timedelta(hours=3):
            return False
        self.parametres.etat["briefing_auto_le"] = aujourdhui
        actions.notifier("O.V.E.R.", "Ton briefing du jour est prêt.")
        self.faire_briefing()   # enregistre aussi les paramètres
        return True

    def rendez_vous_proches(self, maintenant):
        """Prévient N minutes avant chaque rendez-vous du jour (lu par l'application, comme pour le briefing)."""
        minutes = self.parametres["proactif_rdv"]
        if not minutes or not actions.SYSTEME:
            return []
        try:
            ok, _, donnees = actions.SYSTEME("agenda", agenda=True, rappels=False)
        except Exception:
            return []
        if not ok:
            return []
        aujourdhui = maintenant.date().isoformat()
        deja = self.parametres.etat.get("rdv_alertes")
        deja = [c for c in deja if isinstance(c, str) and c.startswith(aujourdhui)] if isinstance(deja, list) else []
        prevenus = []
        for evenement in (donnees or {}).get("evenements") or []:
            titre = str(evenement.get("titre") or "").strip()[:120]
            if not titre or evenement.get("journee"):
                continue
            h, _, m = str(evenement.get("heure") or "").partition(":")
            try:
                debut = maintenant.replace(hour=int(h), minute=int(m or 0), second=0, microsecond=0)
            except ValueError:
                continue
            ecart = (debut - maintenant).total_seconds() / 60
            cle = f"{aujourdhui} {debut.hour:02d}:{debut.minute:02d} {titre}"
            if 0 <= ecart <= minutes and cle not in deja:
                deja.append(cle)
                reste = max(1, round(ecart))
                texte = f"Rendez-vous à {debut.hour} h {debut.minute:02d} : {titre} (dans {reste} min)."
                actions.notifier("O.V.E.R.", texte)
                self.interface.alerte(texte)
                prevenus.append(texte)
        if prevenus:
            self.parametres.etat["rdv_alertes"] = deja[-50:]
            try:
                self.parametres.sauvegarder()
            except OSError:
                pass
        return prevenus

    def pluie_du_jour(self, maintenant):
        """Une fois par matin (dès 7 h), s'il risque de pleuvoir : une alerte. Le web est lu à part, sans bloquer."""
        if not self.parametres["proactif_pluie"] or maintenant.hour < 7 or not reglages.RECHERCHE_WEB:
            return False
        aujourdhui = maintenant.date().isoformat()
        derniere = getattr(self, "_essai_pluie", None)
        if self.parametres.etat.get("pluie_le") == aujourdhui or (derniere and maintenant - derniere <
                                                                  datetime.timedelta(minutes=30)):
            return False
        ville = self.parametres["briefing_ville"] or self.cerveau.utilisateur.get("lieu", "")
        if not ville:
            return False
        self._essai_pluie = maintenant

        def regarder():
            try:
                risque, lieu = briefing.risque_de_pluie(ville, self.parametres)
            except Exception:
                return   # pas de réseau : on réessaiera dans une demi-heure
            self.parametres.etat["pluie_le"] = aujourdhui
            try:
                self.parametres.sauvegarder()
            except OSError:
                pass
            if risque is not None and risque >= self.SEUIL_PLUIE:
                texte = f"Il risque de pleuvoir aujourd'hui à {lieu} ({risque} %) : pense au parapluie."
                actions.notifier("O.V.E.R.", texte)
                self.interface.alerte(texte)

        threading.Thread(target=regarder, name="pluie", daemon=True).start()
        return True

    # --- documents (documents.py) ---

    def dossier_import(self):
        return os.path.join(os.path.dirname(os.path.abspath(self.cerveau.chemin)), "import")

    def ouvrir_document(self, chemin, nom=None, pages=0, depuis_application=False):
        """Ouvre un document : depuis l'application, le texte déjà tiré par macOS (import/…, effacé une fois lu) ;
        depuis le Terminal (/lire), le fichier lui-même. Renvoie True s'il est ouvert."""
        chemin = os.path.realpath(str(chemin or ""))
        if depuis_application:
            dossier = os.path.realpath(self.dossier_import())
            # l'application n'écrit que là, et sous ce nom : rien d'autre n'est lu (ni effacé)
            if os.path.dirname(chemin) != dossier or os.path.basename(chemin) != "document.txt":
                self.interface.erreur("Document refusé : il doit passer par l'application.")
                return False
        nom = " ".join(str(nom or os.path.basename(chemin)).split())[:120] or "document"
        try:
            texte = module_documents.lire_fichier(chemin)
        except module_documents.ErreurDocument as erreur:
            self.interface.erreur(f"Je ne peux pas lire « {nom} » : {erreur}.")
            return False
        except OSError as erreur:
            self.interface.erreur(f"Je ne peux pas lire « {nom} » : {erreur}.")
            return False
        finally:
            if depuis_application:
                try:
                    os.remove(chemin)   # le texte est en mémoire : la copie disparaît du disque
                except OSError:
                    pass
        if not texte.strip():
            self.interface.erreur(f"Je ne trouve aucun texte dans « {nom} » : un document scanné (une image de "
                                  "texte) ne se lit pas encore.")
            return False
        try:
            pages = max(0, int(pages or 0))
        except (TypeError, ValueError):
            pages = 0
        self.document = module_documents.Document(nom, texte, pages)
        description = self.document.description()
        annonce = (f"📄 J'ai ouvert « {nom} » ({description}). Pose-moi une question dessus, ou demande-moi "
                   "de le résumer.")
        if self.document.tronque:
            annonce += " Il est très long : je n'en ai gardé que le début."
        self.interface.dire(annonce)
        # dans la conversation : le modèle sait qu'un document est ouvert (son texte n'y est pas gardé)
        self.historique.append({"role": "user", "affichage": f"📄 {nom}",
                                "content": f"(Programme O.V.E.R. : l'utilisateur t'a donné le document « {nom} », "
                                           f"{description}. Les passages utiles seront joints à ses questions.)"})
        self.historique.append({"role": "assistant", "affichage": annonce,
                                "content": f"J'ai le document « {nom} » sous la main : pose-moi tes questions."})
        self.faire_de_la_place(garder_fin=2)
        self.sauver_conversation()
        self.envoyer_conversations()
        return True

    def tokens_libres_pour_document(self):
        """Tokens de document que la mémoire du modèle peut prendre en plus de la conversation (au plus 60 %)."""
        libre = self.budget - compter_tokens(self.modele, self.historique) - 250
        return max(0, int(min(libre, self.budget * 0.6)))

    def taille_extraits(self):
        """La même place, en caractères (estimation : les passages sont ensuite ajustés au token près)."""
        return int(self.tokens_libres_pour_document() * module_documents.CARACTERES_PAR_TOKEN)

    def extraits_du_document(self, saisie):
        """Les passages du document ouvert utiles pour ce message (None : pas de document, ou rien de lié)."""
        if self.document is None:
            return None
        taille = self.taille_extraits()
        passages = self.document.passages_pertinents(saisie, taille)
        if not passages and module_documents.parle_du_document(saisie):
            # « que dit ce document ? » sans mot précis : son début
            passages, total = [], 0
            for passage in self.document.passages:
                if total + len(passage) > taille:
                    break
                passages.append(passage)
                total += len(passage)
        return passages or None

    def message_avec_extraits(self, saisie, extraits, introduction=None):
        """Le message de l'utilisateur et les passages du document, raccourcis jusqu'à tenir dans la mémoire."""
        nom = self.document.nom if self.document else "document"
        introduction = introduction or (f"extraits du document « {nom} » ouvert par l'utilisateur ; réponds d'après "
                                        "eux, cite la page seulement si elle est indiquée ([Page N]), et dis-le si la "
                                        "réponse n'y est pas")
        extraits = list(extraits)
        while True:
            contenu = f"{saisie}\n\n(Programme O.V.E.R. : {introduction}.)\n\n" + "\n\n[…]\n\n".join(extraits)
            essai = self.historique + [{"role": "user", "content": contenu}]
            if compter_tokens(self.modele, essai) <= self.budget or len(extraits) <= 1:
                break
            extraits.pop()   # le dernier passage saute, jusqu'à ce que ça tienne
        # même un seul passage est trop long pour la mémoire : on le coupe, au token près
        while len(contenu) > len(saisie) + 400 and compter_tokens(
                self.modele, [self.historique[0], {"role": "user", "content": contenu}]) > self.budget * 0.9:
            contenu = contenu[:int(len(contenu) * 0.8)]
        return contenu

    def resumer_morceau(self, texte, numero, total):
        """Résumé intermédiaire d'un morceau (non affiché), pour le résumé d'un long document."""
        nom = self.document.nom if self.document else "document"
        messages = [{"role": "system", "content": "Tu résumes fidèlement, en français, sans rien inventer."},
                    {"role": "user", "content": f"Résume en 3 à 5 phrases la partie {numero} sur {total} du document "
                                                f"« {nom} » :\n\n{texte}"}]
        with zone_interruptible(), VERROU_MODELE:
            reponse = self.modele.create_chat_completion(messages=messages, max_tokens=220, temperature=0.2)
        resume = " ".join(str(reponse["choices"][0]["message"].get("content") or "").split())
        # pas de résumé (réponse vide) : le début du morceau, pour ne pas perdre cette partie
        return resume or " ".join(texte.split())[:400] + "…"

    def resumer_document(self, saisie):
        """« Résume-le » : d'un coup si le document tient dans la mémoire du modèle ; sinon par morceaux."""
        document = self.document
        libres = self.tokens_libres_pour_document()
        taille = int(libres * module_documents.CARACTERES_PAR_TOKEN)
        # tient d'un coup ? compté au token près (seulement s'il a une chance de tenir : compter coûte)
        if len(document.texte) <= libres * 6 and self.tokens(document.texte) <= libres:
            self.repondre(saisie, extraits=[document.texte])
            return
        morceaux = document.morceaux_pour_resume()
        minutes = max(1, round(len(morceaux) * 1.2))
        if len(morceaux) > 40:
            reponse = self.interface.demander(f"Ce document est très long : le résumer me prendra environ {minutes} "
                                              "minutes. J'y vais ?", choix=[("Oui", "o"), ("Non", "n")])
            decision, _ = interpreter_confirmation(reponse or "")
            if decision != "oui":
                self.interface.info("D'accord. Pose-moi plutôt une question précise : je chercherai les bons passages.")
                return
        self.interface.info(f"Document long : je le lis en {len(morceaux)} morceaux (environ {minutes} min). "
                            f"Tu peux arrêter avec le bouton Arrêter ({plateforme.PROFIL.touche_arreter}).")
        resumes = []
        try:
            while True:
                for numero, morceau in enumerate(morceaux, 1):
                    self.interface.info(f"Lecture : morceau {numero} sur {len(morceaux)}…")
                    resumes.append(self.resumer_morceau(morceau, numero, len(morceaux)))
                # trop de résumés pour la mémoire : on résume les résumés (par groupes), jusqu'à ce que ça tienne
                if sum(len(r) for r in resumes) <= taille or len(resumes) <= 1:
                    break
                morceaux = module_documents.decouper("\n\n".join(resumes), module_documents.TAILLE_MORCEAU)
                if len(morceaux) >= len(resumes):
                    break
                resumes = []
        except KeyboardInterrupt:
            self.interface.info("Résumé arrêté.")
            return
        finally:
            self.prechauffer()   # le modèle a lu autre chose : il relit la conversation en arrière-plan
        parties = [f"Partie {n} : {r}" for n, r in enumerate(resumes, 1) if r]
        self.repondre(saisie, extraits=parties,
                      introduction=f"résumés successifs des parties du document « {document.nom} », faits par toi ; "
                                   "rédige à partir d'eux le résumé demandé, sans répéter « partie 1, partie 2 »")

    def commande_document(self, argument):
        """/document (lequel est ouvert), /document fermer, /lire chemin."""
        mot = forme_nom(argument.split(" ", 1)[0]) if argument else ""
        if mot in ("fermer", "ferme", "close", "oublie"):
            if self.document:
                self.interface.info(f"Document « {self.document.nom} » fermé.")
            self.document = None
            return
        if self.document:
            self.interface.info(f"Document ouvert : « {self.document.nom} » ({self.document.description()})  ·  "
                                "/document fermer")
        else:
            self.interface.info("Aucun document ouvert. Glisse un fichier dans la discussion (application), "
                                "ou /lire chemin/du/fichier (Terminal).")

    def message_taches(self, genre, commande):
        """Liste des tâches de l'application : lire, ajouter, cocher, reporter, supprimer."""
        ident = str(commande.get("id") or "")
        texte, quand = commande.get("texte"), commande.get("quand")
        if genre == "tache_ajouter" and isinstance(texte, str):   # un texte abîmé (objet, liste) est ignoré
            tache, erreur = self.ajouter_tache(texte[:module_taches.LONGUEUR_MAX * 2])
            if erreur:
                self.interface_brute.erreur(erreur)
        elif genre == "tache_cocher":
            self.cocher_tache(ident, commande.get("faite") is not False)
        elif genre == "tache_supprimer":
            with self._verrou_taches:
                if self.taches.supprimer(ident):
                    self.enregistrer_taches()
        elif genre == "tache_reporter" and isinstance(quand, str):
            echeance, avec_heure, _ = module_taches.lire_echeance(quand[:100])
            with self._verrou_taches:
                if self.taches.reporter(ident, echeance, avec_heure):
                    self.enregistrer_taches()
        self.envoyer_taches()

    def message_conversations(self, genre, commande):
        """Liste latérale de l'application : lister, nouvelle, ouvrir, renommer, supprimer, chercher."""
        ident = str(commande.get("id") or "")
        if genre == "conversation_chercher":
            texte = str(commande.get("texte") or "")[:200]
            self.interface_brute.resultats_conversations(texte, self.archive.chercher(texte) if self.archive else [])
            return
        if genre != "conversations" and self.occupe:
            # une question attend sa réponse (confirmation, cerveau…) : on ne change rien en plein tour
            self.interface_brute.erreur("Termine d'abord ce qui est en cours (réponds à la question).")
        elif genre == "conversation_nouvelle":
            if self.nouvelle_conversation():
                self.montrer_conversation()
                return
        elif genre == "conversation_ouvrir":
            erreur = self.ouvrir_conversation(ident)
            if erreur:
                self.interface_brute.erreur(erreur)
            else:
                self.montrer_conversation()
                return
        elif genre == "conversation_renommer":
            erreur = self.renommer_conversation(ident, commande.get("titre"))
            if erreur:
                self.interface_brute.erreur(erreur)
        elif genre == "conversation_supprimer":
            courante = ident == self.conversation.ident
            if self.supprimer_conversation(ident) and courante:
                self.montrer_conversation()
                return
        self.envoyer_conversations()

    def conversation_numero(self, argument):
        """« 2 » → la 2ᵉ conversation de la liste (la plus récente est la 1). Renvoie (élément, erreur)."""
        liste = self.liste_conversations()
        if not argument.strip().isdigit():
            return None, "Donne le numéro de la conversation (voir /conversations)."
        numero = int(argument)
        if not 1 <= numero <= len(liste):
            return None, f"Pas de conversation n° {numero} : il y en a {len(liste)} (voir /conversations)."
        return liste[numero - 1], ""

    def commande_conversations(self, nom, argument):
        """/conversations, /nouvelle, /ouvrir n, /renommer titre, /supprimer n, /chercher texte."""
        interface = self.interface
        if nom == "conversations":
            liste = self.liste_conversations()
            lignes = []
            for numero, element in enumerate(liste, 1):
                date = element["modifiee_le"][:16].replace("T", " à ")
                marque = "▸ " if element["courante"] else ""
                lignes.append(f"{numero}. {marque}{element['titre']} — {element['echanges']} échange(s), {date}")
            interface.dire("**Tes conversations**\n" + "\n".join(lignes)
                           + "\n\n_/ouvrir n · /renommer titre · /supprimer n · /chercher texte · /nouvelle_")
        elif nom == "nouvelle":
            if self.nouvelle_conversation():
                self.montrer_conversation()
            interface.info("Nouvelle conversation : je t'écoute.")
        elif nom == "ouvrir":
            element, erreur = self.conversation_numero(argument)
            erreur = erreur or self.ouvrir_conversation(element["id"])
            if erreur:
                interface.erreur(erreur)
            else:
                self.montrer_conversation()
                interface.info(f"Conversation « {self.conversation.titre} » ouverte.")
        elif nom == "renommer":
            erreur = self.renommer_conversation(self.conversation.ident, argument)
            if erreur:
                interface.erreur(erreur)
            else:
                interface.info(f"Conversation renommée : « {self.conversation.titre} ».")
                self.envoyer_conversations()
        elif nom == "supprimer":
            element, erreur = self.conversation_numero(argument)
            if erreur:
                interface.erreur(erreur)
                return
            reponse = interface.demander(f"J'efface pour de bon la conversation « {element['titre']} » ?",
                                         choix=[("Oui", "o"), ("Non", "n")])
            decision, _ = interpreter_confirmation(reponse or "")
            if decision != "oui":
                interface.info("Rien n'est effacé.")
                return
            courante = element["courante"]
            if self.supprimer_conversation(element["id"]):
                if courante:
                    self.montrer_conversation()
                interface.info("Conversation effacée.")
                self.envoyer_conversations()
        elif nom == "chercher":
            if not argument.strip():
                interface.erreur("Écris ce qu'il faut retrouver : /chercher Filou")
                return
            resultats = self.archive.chercher(argument) if self.archive else []
            if not resultats:
                interface.info(f"Aucune conversation ne parle de « {argument.strip()} ».")
                return
            numeros = {element["id"]: numero for numero, element in enumerate(self.liste_conversations(), 1)}
            lignes = [f"{numeros.get(r['id'], '?')}. {r['titre']} — {r['extrait']}" for r in resultats]
            interface.dire(f"**« {argument.strip()} » dans tes conversations**\n" + "\n".join(lignes)
                           + "\n\n_/ouvrir n pour en rouvrir une_")

    def commande(self, saisie):
        """Exécute une commande /…  Renvoie False pour quitter."""
        nom, _, argument = saisie.partition(" ")
        nom = nom.lower()
        argument = argument.strip()
        interface = self.interface

        if nom in ("/quitter", "/q", "/quit", "/exit"):
            return False

        if nom == "/aide":
            lignes = ((LIGNES_AIDE_ACTIONS if reglages.ACTIONS_MAC else [])
                      + (LIGNES_AIDE_WEB if reglages.RECHERCHE_WEB else []) + LIGNES_AIDE_REGLAGES + LIGNES_AIDE)
            interface.afficher_aide(lignes)

        elif nom == "/web" and reglages.RECHERCHE_WEB:
            if not argument:
                interface.erreur("Écris ce qu'il faut chercher après la commande : /web iaover.fr")
            else:
                self.repondre(f"Cherche sur le web : {argument}", requete_directe=argument)

        elif nom == "/effacer":
            self.effacer_conversation()
            self.rafraichir_consigne()
            self.prechauffer()
            self.envoyer_conversations()
            interface.info("Conversation effacée (le cerveau est gardé).")

        elif forme_nom(nom) in ("lire", "ouvrir document", "doc"):
            if not argument:
                interface.erreur("Donne le chemin du fichier : /lire ~/Documents/rapport.txt")
            else:
                self.ouvrir_document(os.path.expanduser(argument.strip().strip("'\"")))
        elif forme_nom(nom) in ("document", "documents"):
            self.commande_document(argument)

        elif forme_nom(nom) in ("taches", "tache", "todo", "a faire", "afaire"):
            self.commande_taches(argument)
        elif forme_nom(nom) in ("fait", "faite"):
            self.commande_taches("fait " + argument)

        elif forme_nom(nom) in ("conversations", "conversation", "conv", "historique"):
            self.commande_conversations("conversations", argument)
        elif forme_nom(nom) in ("nouvelle", "nouveau", "new"):
            self.commande_conversations("nouvelle", argument)
        elif forme_nom(nom) in ("ouvrir", "open"):
            self.commande_conversations("ouvrir", argument)
        elif forme_nom(nom) in ("renommer", "titre", "rename"):
            self.commande_conversations("renommer", argument)
        elif forme_nom(nom) in ("supprimer", "delete"):
            self.commande_conversations("supprimer", argument)
        elif forme_nom(nom) in ("chercher", "rechercher", "trouver", "search"):
            self.commande_conversations("chercher", argument)

        elif nom == "/cerveau":
            self.commande_cerveau(argument)

        # anciennes commandes, gardées : elles passent par /cerveau
        elif nom == "/retiens":
            self.commande_cerveau("ajoute " + argument)
        elif nom == "/oublie":
            self.commande_cerveau("oublie " + argument)
        elif nom == "/modifier":
            self.commande_cerveau("questions")

        elif forme_nom(nom) in ("reglages", "reglage", "parametres", "parametre", "settings", "preferences"):
            self.commande_reglages(argument)

        elif nom == "/voix":
            self.commande_voix(argument)

        elif forme_nom(nom) in ("ecoute", "ecouter", "micro"):
            self.commande_ecoute(argument)

        elif forme_nom(nom) in ("demarrage", "session", "lancement"):
            self.commande_demarrage(argument)

        elif forme_nom(nom) in ("tais toi", "taistoi", "chut", "stop", "silence"):
            interface.info("D'accord, je me tais.")

        elif nom == "/briefing":
            self.faire_briefing()

        else:
            interface.erreur("Commande inconnue. Tape /aide.")
        return True


def memoire_active():
    """La lecture du modèle n'est gardée sur le disque que si la conversation l'est aussi."""
    return bool(reglages.MEMOIRE_SUR_DISQUE and reglages.GARDER_CONVERSATION)


def ouvrir_session(interface, chemin_modele=None, chemin_cerveau=None, nb_fils=0):
    """Charge le cerveau et le modèle. Renvoie (session, infos) ; lève RuntimeError si le modèle manque."""
    chemin_modele = os.path.abspath(chemin_modele or reglages.CHEMIN_MODELE)
    if not os.path.isfile(chemin_modele):
        raise RuntimeError(f"Modèle introuvable : {chemin_modele}. Lance d'abord : bash installer.sh")
    chemin_cerveau = os.path.abspath(chemin_cerveau or reglages.CHEMIN_CERVEAU)
    cerveau = Cerveau.charger(chemin_cerveau)
    # la conversation est rangée à côté du cerveau
    chemin_conversation = os.path.join(os.path.dirname(chemin_cerveau), "conversation.json")
    dossier = os.path.dirname(chemin_cerveau)
    parametres = Parametres.charger(os.path.join(dossier, "parametres.json"))
    parametres.appliquer_systeme()   # tes choix (web, actions, créativité…) passent avant reglages.py
    nb_fils = nb_fils if nb_fils > 0 else nombre_coeurs_physiques()
    modele, duree = charger_modele(chemin_modele, nb_fils)
    # mémoire du modèle gardée sur le disque : seulement si la conversation est gardée elle aussi
    recharges = 0
    carte = memoire_modele.carte_identite(chemin_modele, reglages.TAILLE_CONTEXTE, reglages.TAILLE_LOT_LECTURE)
    sauvegarde = memoire_modele.Sauvegarde(modele, dossier, carte, VERROU_MODELE)
    sauvegarde.actif = memoire_active()
    if sauvegarde.actif:
        debut = time.perf_counter()
        recharges = memoire_modele.recharger(modele, dossier, carte)
        duree += time.perf_counter() - debut
        sauvegarde.connaitre(recharges)
    else:
        memoire_modele.effacer(dossier)
    infos = {
        "nom_modele": os.path.basename(chemin_modele).replace(".gguf", ""),
        "nb_fils": nb_fils,
        "duree_chargement": duree,
        "taille_contexte": reglages.TAILLE_CONTEXTE,
        "recherche_web": reglages.RECHERCHE_WEB,
        "actions": reglages.ACTIONS_MAC,
        "version": identite.VERSION,
        "memoire_rechargee": recharges,
    }
    session = Session(modele, cerveau, interface, chemin_conversation, parametres=parametres, sauvegarde=sauvegarde,
                      tokens_recharges=recharges)
    return session, infos
