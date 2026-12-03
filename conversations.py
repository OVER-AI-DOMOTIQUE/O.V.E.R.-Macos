# -*- coding: utf-8 -*-
"""
Conversations d'O.V.E.R. — plusieurs discussions gardées, chacune dans son fichier.

  <tes données>/conversations/          (dossier lisible par toi seul)
    20261130-131802-a3f9.json           une conversation : titre, dates, tous ses messages

Chaque fichier garde la conversation entière, telle qu'elle a été vue. Le modèle, lui, n'en relit
que la fin (sa mémoire de travail est limitée) : c'est la Session qui choisit ce qu'il relit.
La conversation ouverte est notée dans parametres.json (« conversation »).

Avant la 0.2, il n'y avait qu'une conversation (conversation.json, à côté du cerveau) : elle devient
la première de la liste, puis l'ancien fichier est effacé.

Rien ici ne parle au modèle : lister, ouvrir, renommer, effacer et chercher sont instantanés.
"""

import datetime
import json
import os
import re
import secrets
import tempfile
import unicodedata

import plateforme

VERSION_FICHIER = 2          # même format de messages que conversation.json (version 2)
LONGUEUR_TITRE = 48          # titre automatique : début du premier message
LONGUEUR_TITRE_MAX = 80      # titre choisi par l'utilisateur
LONGUEUR_EXTRAIT = 90        # extrait montré dans les résultats d'une recherche
RESULTATS_MAX = 30
_MOTIF_IDENT = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")


# --- outils ---------------------------------------------------------------------------------------

def maintenant():
    """Date ISO à la milliseconde : deux échanges dans la même seconde restent dans le bon ordre."""
    return datetime.datetime.now().isoformat(timespec="milliseconds")


def nouvel_identifiant():
    """20261130-131802-a3f9 : trié par date de création, impossible à confondre avec un chemin."""
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


def identifiant_valide(ident):
    return isinstance(ident, str) and bool(_MOTIF_IDENT.match(ident))


def forme_simple(texte):
    """Minuscules, sans accents ni espaces multiples : « Élan  vital » → « elan vital » (pour chercher)."""
    decompose = unicodedata.normalize("NFD", texte.casefold())
    return " ".join("".join(c for c in decompose if unicodedata.category(c) != "Mn").split())


def titre_automatique(texte):
    """Le début du premier message, sur une ligne, coupé à un mot : « Quel temps fera-t-il demain à… »."""
    ligne = " ".join(str(texte or "").split())
    if not ligne:
        return "Nouvelle conversation"
    if len(ligne) <= LONGUEUR_TITRE:
        return ligne
    coupe = ligne[:LONGUEUR_TITRE].rsplit(" ", 1)[0] or ligne[:LONGUEUR_TITRE]
    return coupe.rstrip(" ,;:.!?-") + "…"


def texte_visible(message):
    """Ce que l'utilisateur a vu d'un message (rien pour les résultats web cachés)."""
    if message.get("role") == "user":
        texte = message.get("affichage", message.get("content"))
    else:
        texte = message.get("affichage")
        if texte is None and "affichage" not in message:
            texte = message.get("content")
    return texte if isinstance(texte, str) else ""


def messages_propres(messages):
    """Garde les messages bien formés, dans l'ordre utilisateur / O.V.E.R. ; s'arrête au premier désordre
    (un fichier abîmé ou modifié à la main ne doit pas glisser un faux message « system » au modèle)."""
    propres = []
    for message in messages if isinstance(messages, list) else []:
        if not (isinstance(message, dict) and isinstance(message.get("content"), str)):
            break
        attendu = "user" if len(propres) % 2 == 0 else "assistant"
        if message.get("role") != attendu:
            break
        propre = {"role": attendu, "content": message["content"]}
        if "affichage" in message and (message["affichage"] is None or isinstance(message["affichage"], str)):
            propre["affichage"] = message["affichage"]
        for cle in ("resultats", "notes"):   # comptes rendus d'actions (réponses), notes du programme (messages)
            valeur = message.get(cle)
            if isinstance(valeur, list) and valeur and all(isinstance(r, str) for r in valeur):
                propre[cle] = valeur
        if message.get("web") is True:
            propre["web"] = True
        propres.append(propre)
    if len(propres) % 2:
        propres.pop()   # une question restée sans réponse
    return propres


def ecrire_json(chemin, donnees):
    """Écriture sûre (fichier temporaire puis remplacement), lisible par toi seul."""
    dossier = os.path.dirname(os.path.abspath(chemin))
    descripteur, temporaire = tempfile.mkstemp(prefix=".conversation-", suffix=".tmp", dir=dossier)
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
            json.dump(donnees, fichier, ensure_ascii=False, indent=1)
        os.chmod(temporaire, 0o600)
        plateforme.remplacer(temporaire, chemin)
    except BaseException:
        try:
            os.remove(temporaire)
        except OSError:
            pass
        raise


# --- une conversation -----------------------------------------------------------------------------

class Conversation:
    def __init__(self, ident=None, titre="", titre_auto=True, creee_le=None, modifiee_le=None, messages=None):
        self.ident = ident or nouvel_identifiant()
        self.titre = titre or "Nouvelle conversation"
        self.titre_auto = titre_auto
        self.creee_le = creee_le or maintenant()
        self.modifiee_le = modifiee_le or self.creee_le
        self.messages = messages or []

    def nb_echanges(self):
        return sum(1 for message in self.messages if message["role"] == "user" and message.get("affichage", "") is not None)

    def resume(self, courante=None):
        return {"id": self.ident, "titre": self.titre, "modifiee_le": self.modifiee_le,
                "echanges": self.nb_echanges(), "courante": self.ident == courante}

    def en_json(self):
        return {"version": VERSION_FICHIER, "id": self.ident, "titre": self.titre, "titre_auto": self.titre_auto,
                "creee_le": self.creee_le, "modifiee_le": self.modifiee_le, "messages": self.messages}


# --- toutes les conversations ---------------------------------------------------------------------

class Archive:
    """Le dossier des conversations. Les erreurs de lecture ne bloquent jamais : un fichier abîmé est ignoré."""

    def __init__(self, dossier):
        self.dossier = dossier
        self.probleme = ""   # dernier souci de lecture, à signaler une fois

    def preparer(self):
        os.makedirs(self.dossier, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.dossier, 0o700)
        except OSError:
            pass

    def chemin(self, ident):
        return os.path.join(self.dossier, ident + ".json")

    def charger(self, ident):
        """La conversation, ou None si elle n'existe pas ou est illisible (self.probleme dit pourquoi)."""
        if not identifiant_valide(ident):
            return None
        try:
            with open(self.chemin(ident), "r", encoding="utf-8") as fichier:
                donnees = json.load(fichier)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            self.probleme = "Une conversation est illisible : je l'ai laissée de côté."
            return None
        if not isinstance(donnees, dict) or donnees.get("version") != VERSION_FICHIER:
            self.probleme = "Une conversation d'un format inconnu a été laissée de côté."
            return None
        titre = donnees.get("titre") if isinstance(donnees.get("titre"), str) else ""
        dates = [donnees.get(cle) if isinstance(donnees.get(cle), str) else None for cle in ("creee_le", "modifiee_le")]
        return Conversation(ident, titre[:LONGUEUR_TITRE_MAX], donnees.get("titre_auto") is not False, dates[0],
                            dates[1], messages_propres(donnees.get("messages")))

    def enregistrer(self, conversation):
        """Une conversation sans aucun échange n'est jamais écrite (pas de fichier vide dans la liste)."""
        if not conversation.messages:
            return False
        self.preparer()
        ecrire_json(self.chemin(conversation.ident), conversation.en_json())
        return True

    def effacer(self, ident):
        if not identifiant_valide(ident):
            return False
        try:
            os.remove(self.chemin(ident))
            return True
        except FileNotFoundError:
            return False

    def identifiants(self):
        try:
            noms = os.listdir(self.dossier)
        except OSError:
            return []
        return sorted((nom[:-5] for nom in noms if nom.endswith(".json") and identifiant_valide(nom[:-5])),
                      reverse=True)

    def toutes(self):
        """Toutes les conversations lisibles, la plus récemment modifiée d'abord."""
        liste = [conversation for conversation in map(self.charger, self.identifiants()) if conversation]
        return sorted(liste, key=lambda c: (c.modifiee_le[:23].ljust(23, "0"), c.ident), reverse=True)

    def liste(self, courante=None):
        return [conversation.resume(courante) for conversation in self.toutes()]

    def chercher(self, texte):
        """Les conversations dont le titre ou un message contient le texte (sans tenir compte des accents
        ni des majuscules), avec un extrait autour de la première occurrence."""
        cherche = forme_simple(str(texte or ""))
        if not cherche:
            return []
        resultats = []
        for conversation in self.toutes():
            extrait = ""
            if cherche in forme_simple(conversation.titre):
                extrait = conversation.titre
            for message in conversation.messages:
                if extrait:
                    break
                visible = " ".join(texte_visible(message).split())
                position = forme_simple(visible).find(cherche)
                if position >= 0:
                    extrait = extrait_autour(visible, position, len(cherche))
            if extrait:
                resultats.append({"id": conversation.ident, "titre": conversation.titre, "extrait": extrait,
                                  "modifiee_le": conversation.modifiee_le})
            if len(resultats) >= RESULTATS_MAX:
                break
        return resultats

    def reprendre_ancienne(self, chemin_ancien):
        """Avant la 0.2 : conversation.json (une seule conversation) devient la première de la liste.
        Renvoie la conversation créée, ou None. L'ancien fichier n'est effacé qu'une fois la copie écrite."""
        if not chemin_ancien or not os.path.isfile(chemin_ancien):
            return None
        try:
            with open(chemin_ancien, "r", encoding="utf-8") as fichier:
                contenu = fichier.read()
            donnees = json.loads(contenu) if contenu.strip() else {}
        except (OSError, ValueError):
            self.probleme = "L'ancienne conversation était illisible : je repars de zéro."
            donnees = None
        conversation = None
        if isinstance(donnees, dict) and donnees.get("version") == VERSION_FICHIER:
            messages = messages_propres(donnees.get("messages"))
            if messages:
                premier = next((texte_visible(m) for m in messages if m["role"] == "user" and texte_visible(m)), "")
                date = donnees.get("enregistre_le") if isinstance(donnees.get("enregistre_le"), str) else None
                conversation = Conversation(titre=titre_automatique(premier), creee_le=date, modifiee_le=date,
                                            messages=messages)
                try:
                    self.enregistrer(conversation)
                except OSError:
                    return None   # on réessaiera au prochain lancement, l'ancien fichier est gardé
        elif isinstance(donnees, dict) and donnees:
            # avant la 0.7, les comptes rendus d'actions étaient mêlés aux réponses : rien à reprendre
            self.probleme = "Nouvelle version : je repars d'une conversation vierge (mon cerveau est gardé)."
        try:
            os.remove(chemin_ancien)
        except OSError:
            pass
        return conversation


def extrait_autour(texte, position, longueur):
    """« …tu m'as parlé de Filou hier soir… » : quelques mots de part et d'autre de ce qui a été trouvé.
    La position vient de la forme simple du texte ; les accents retirés ne changent pas la longueur des
    lettres précomposées (é → e), assez proche pour un extrait."""
    marge = max(0, (LONGUEUR_EXTRAIT - longueur) // 2)
    debut, fin = max(0, position - marge), min(len(texte), position + longueur + marge)
    # on ne coupe pas un mot en deux : l'extrait commence et finit sur un mot entier
    if debut > 0 and not texte[debut - 1].isspace():
        espace = texte.find(" ", debut, position)
        debut = espace + 1 if espace >= 0 else debut
    if fin < len(texte) and not texte[fin].isspace():
        espace = texte.rfind(" ", position + longueur, fin)
        fin = espace if espace >= 0 else fin
    extrait = texte[debut:fin].strip()
    return ("…" if debut > 0 else "") + extrait + ("…" if fin < len(texte) else "")
