# -*- coding: utf-8 -*-
"""
Tâches d'O.V.E.R. — ta liste de choses à faire, avec une échéance si tu en donnes une.

  <tes données>/taches.json     (lisible par toi seul)

« Note que je dois relancer le devis Dupont vendredi » → une tâche « Relancer le devis Dupont » pour
vendredi. Avec une heure (« demain à 14h »), O.V.E.R. te relance à l'heure dite, tant qu'il est ouvert
(même en arrière-plan) ; sans heure, elle apparaît dans le point des tâches du jour (à l'ouverture,
au premier message de la journée et dans le briefing).

Tout se passe sur ton Mac : la liste n'est envoyée nulle part. Les tâches faites restent visibles
quinze jours (pour pouvoir décocher une erreur), puis disparaissent.
"""

import datetime
import json
import os
import re
import secrets
import tempfile
import unicodedata

import plateforme

VERSION_FICHIER = 1
LONGUEUR_MAX = 200            # caractères pour le texte d'une tâche
NOMBRE_MAX = 300              # tâches gardées au plus (ouvertes et faites)
GARDER_FAITES_JOURS = 15
HEURE_PAR_DEFAUT = 9          # « demain matin », « lundi à » sans heure lisible : 9 h

JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = ("janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout", "septembre", "octobre",
        "novembre", "decembre")
MOIS_AFFICHES = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")


def sans_accents(texte):
    return "".join(c for c in unicodedata.normalize("NFD", texte) if unicodedata.category(c) != "Mn")


def maintenant_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


# --- Lire une échéance dans une phrase en français ---------------------------------------------------

_HEURE = r"(?:(?:a|vers|pour|des|avant)\s+)?(?P<h>\d{1,2})\s*(?:h|:)\s*(?P<m>\d{2})?(?!\d)"
_MOMENTS_JOURNEE = {"matin": 9, "midi": 12, "apres-midi": 14, "apres midi": 14, "soir": 19}


def _heure_dans(texte):
    """(heures, minutes, début, fin) de la première heure écrite (« à 14h30 », « 9:15 », « à midi »), ou None."""
    trouve = re.search(r"(?<![\w/-])" + _HEURE, texte)
    if trouve:
        heures, minutes = int(trouve.group("h")), int(trouve.group("m") or 0)
        if heures <= 23 and minutes <= 59:
            return heures, minutes, trouve.start(), trouve.end()
    trouve = re.search(r"\b(?:a|vers)\s+(midi|minuit)\b", texte)
    if trouve:
        return (12 if trouve.group(1) == "midi" else 0), 0, trouve.start(), trouve.end()
    return None


def lire_echeance(texte, maintenant=None):
    """« relancer le devis Dupont vendredi à 14h » → (datetime, avec_heure, « relancer le devis Dupont »).
    Sans date reconnue : (None, False, texte). Comprend : aujourd'hui, ce matin / ce soir / cet après-midi,
    demain (matin, midi, soir), après-demain, un jour de la semaine (« vendredi », « lundi prochain »),
    ce week-end, la semaine prochaine, dans 3 jours / 2 semaines / 1 heure / 20 minutes, le 4, le 4 décembre,
    4/12, 4/12/2026, 2026-12-04 ; et une heure (« à 14h », « 9h30 », « à midi »)."""
    maintenant = maintenant or datetime.datetime.now()
    aujourdhui = maintenant.date()
    simple = sans_accents(texte.lower()).replace("’", "'")
    # les deux textes gardent la même longueur (les accents des lettres françaises sont des signes à part) :
    # les positions trouvées dans la forme simple servent à retirer la date du texte d'origine
    if len(simple) != len(texte):
        simple = "".join(sans_accents(c.lower()) or c for c in texte.replace("’", "'"))
        if len(simple) != len(texte):
            return None, False, texte.strip()
    jour, heure_fixee, morceaux = None, None, []
    relatif = None   # « dans 2 heures » : moment exact

    def retenir(trouve):
        morceaux.append((trouve.start(), trouve.end()))

    precede = r"(?:(?:pour|d'ici|avant|des|a partir de|le|la|ce|cette|cet)\s+)?"
    # dans N unités
    trouve = re.search(r"\bdans\s+(?P<n>\d+|un|une|deux|trois|quatre|cinq|six|sept|huit|dix|quinze)\s+"
                       r"(?P<u>minutes?|min|heures?|h|jours?|semaines?|mois)\b", simple)
    if trouve:
        nombres = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8,
                   "dix": 10, "quinze": 15}
        n = int(trouve.group("n")) if trouve.group("n").isdigit() else nombres[trouve.group("n")]
        unite = trouve.group("u")
        if unite.startswith("min"):
            relatif = maintenant + datetime.timedelta(minutes=n)
        elif unite.startswith("h"):
            relatif = maintenant + datetime.timedelta(hours=n)
        elif unite.startswith("jour"):
            jour = aujourdhui + datetime.timedelta(days=n)
        elif unite.startswith("semaine"):
            jour = aujourdhui + datetime.timedelta(weeks=n)
        else:
            jour = aujourdhui + datetime.timedelta(days=30 * n)
        retenir(trouve)
    # date écrite en chiffres : 2026-12-04, 4/12, 4/12/2026
    if jour is None and relatif is None:
        trouve = re.search(precede + r"\b(?P<a>\d{4})-(?P<mo>\d{1,2})-(?P<j>\d{1,2})\b", simple)
        if trouve:
            try:
                jour = datetime.date(int(trouve.group("a")), int(trouve.group("mo")), int(trouve.group("j")))
                retenir(trouve)
            except ValueError:
                jour = None
    if jour is None and relatif is None:
        trouve = re.search(precede + r"\b(?P<j>\d{1,2})/(?P<mo>\d{1,2})(?:/(?P<a>\d{2,4}))?\b", simple)
        if trouve:
            jour = _date_sans_annee(int(trouve.group("j")), int(trouve.group("mo")), trouve.group("a"), aujourdhui)
            if jour:
                retenir(trouve)
    # le 4 décembre, 4 décembre, le 4
    if jour is None and relatif is None:
        trouve = re.search(precede + r"\b(?:" + "|".join(JOURS) + r")?\s*(?P<j>\d{1,2})(?:er)?\s+(?P<mo>"
                           + "|".join(MOIS) + r")(?:\s+(?P<a>\d{4}))?\b", simple)
        if trouve:
            jour = _date_sans_annee(int(trouve.group("j")), MOIS.index(trouve.group("mo")) + 1, trouve.group("a"),
                                    aujourdhui)
            if jour:
                retenir(trouve)
    if jour is None and relatif is None:
        trouve = re.search(r"\b(?:pour |d'ici |avant )?le\s+(?P<j>\d{1,2})(?:er)?\b(?!\s*(?:h|:|/|\d|"
                           + "|".join(MOIS) + r"))", simple)
        if trouve and 1 <= int(trouve.group("j")) <= 31:
            numero = int(trouve.group("j"))
            mois, annee = aujourdhui.month, aujourdhui.year
            for _ in range(3):
                try:
                    candidat = datetime.date(annee, mois, numero)
                except ValueError:
                    candidat = None
                if candidat and candidat >= aujourdhui:
                    jour = candidat
                    break
                mois, annee = (1, annee + 1) if mois == 12 else (mois + 1, annee)
            if jour:
                retenir(trouve)
    # mots : après-demain, demain, aujourd'hui, ce soir…, jours de la semaine, week-end, semaine prochaine
    if jour is None and relatif is None:
        for motif, decalage in ((r"apres[- ]demain", 2), (r"demain", 1), (r"aujourd'hui|aujourdhui|ce jour", 0)):
            trouve = re.search(precede + r"\b(?:" + motif + r")\b", simple)
            if trouve:
                jour = aujourdhui + datetime.timedelta(days=decalage)
                retenir(trouve)
                break
    if jour is None and relatif is None:
        trouve = re.search(precede + r"\b(?P<jour>" + "|".join(JOURS) + r")(?:\s+(?P<prochain>prochain))?\b", simple)
        if trouve:
            cible = JOURS.index(trouve.group("jour"))
            ecart = (cible - aujourdhui.weekday()) % 7 or 7     # « vendredi » un vendredi : le suivant
            jour = aujourdhui + datetime.timedelta(days=ecart)
            retenir(trouve)
    if jour is None and relatif is None:
        trouve = re.search(precede + r"\b(?:week-end|weekend|week end)\b", simple)
        if trouve:
            jour = aujourdhui + datetime.timedelta(days=(5 - aujourdhui.weekday()) % 7)
            retenir(trouve)
    if jour is None and relatif is None:
        trouve = re.search(precede + r"\bla semaine prochaine\b|\bsemaine prochaine\b", simple)
        if trouve:
            jour = aujourdhui + datetime.timedelta(days=7 - aujourdhui.weekday())   # lundi prochain
            retenir(trouve)
    # moment de la journée (« ce soir », « demain matin ») et heure (« à 14h »)
    trouve = re.search(r"\b(?:ce |cet |dans l')?(?P<moment>matin|apres-midi|apres midi|soir)\b|\ba midi\b", simple)
    if trouve and relatif is None:
        nom = trouve.group("moment") or "midi"
        heure_fixee = (_MOMENTS_JOURNEE[nom], 0)
        if jour is None and re.match(r"(?:ce|cet|cette)\b", simple[trouve.start():]):
            jour = aujourdhui
        retenir(trouve)
    heure = _heure_dans(simple) if relatif is None else None
    if heure:
        heure_fixee = heure[:2]
        morceaux.append((heure[2], heure[3]))
        if jour is None:
            jour = aujourdhui
            if (heure[0], heure[1]) <= (maintenant.hour, maintenant.minute):
                jour += datetime.timedelta(days=1)   # « à 9h » déjà passé : demain
    if relatif is not None:
        moment, avec_heure = relatif.replace(second=0, microsecond=0), True
    elif jour is not None:
        if heure_fixee:
            moment, avec_heure = datetime.datetime.combine(jour, datetime.time(*heure_fixee)), True
        else:
            moment, avec_heure = datetime.datetime.combine(jour, datetime.time(0, 0)), False
    else:
        return None, False, nettoyer_texte(texte)
    reste = texte
    for debut, fin in sorted(morceaux, reverse=True):
        reste = reste[:debut] + " " + reste[fin:]
    return moment, avec_heure, nettoyer_texte(reste)


def _date_sans_annee(numero, mois, annee, aujourdhui):
    """Le 4/12 sans année : le prochain 4 décembre (cette année, ou l'an prochain s'il est passé)."""
    try:
        if annee:
            annee = int(annee)
            annee += 2000 if annee < 100 else 0
            return datetime.date(annee, mois, numero)
        candidat = datetime.date(aujourdhui.year, mois, numero)
        return candidat if candidat >= aujourdhui else datetime.date(aujourdhui.year + 1, mois, numero)
    except ValueError:
        return None


def nettoyer_texte(texte):
    """« que je dois relancer le devis Dupont , » → « Relancer le devis Dupont »."""
    texte = " ".join(str(texte or "").replace("’", "'").split())
    texte = re.sub(r"^(?:que je dois|qu'il faut que je|qu'il faut|il faut que je|il faut|je dois|de|d'|:|-)\s*",
                   "", texte, flags=re.IGNORECASE)
    texte = re.sub(r"\s+(?:pour|avant|d'ici|le|la|et|,)\s*$", "", texte, flags=re.IGNORECASE)
    texte = texte.strip(" ,;:.!-")
    return (texte[:1].upper() + texte[1:])[:LONGUEUR_MAX] if texte else ""


# --- Une tâche ----------------------------------------------------------------------------------------

def echeance_en_texte(echeance, avec_heure):
    if echeance is None:
        return ""
    return echeance.isoformat(timespec="minutes") if avec_heure else echeance.date().isoformat()


def lire_date(texte):
    """« 2026-12-04 » ou « 2026-12-04T14:00 » → (datetime, avec_heure) ; (None, False) sinon."""
    if not isinstance(texte, str) or not texte:
        return None, False
    try:
        if "T" in texte:
            return datetime.datetime.fromisoformat(texte[:16]), True
        return datetime.datetime.combine(datetime.date.fromisoformat(texte[:10]), datetime.time(0, 0)), False
    except ValueError:
        return None, False


class Tache:
    def __init__(self, texte, echeance=None, avec_heure=False, ident=None, creee_le=None, faite_le=None,
                 rappelee=False):
        self.ident = ident or "t" + secrets.token_hex(4)
        self.texte = texte[:LONGUEUR_MAX]
        self.echeance = echeance           # datetime ou None
        self.avec_heure = avec_heure       # faux : seulement le jour compte
        self.creee_le = creee_le or maintenant_iso()
        self.faite_le = faite_le           # date ISO, ou None si à faire
        self.rappelee = rappelee           # relance déjà faite (tâche avec une heure)

    @property
    def faite(self):
        return self.faite_le is not None

    def en_retard(self, maintenant):
        if self.faite or self.echeance is None:
            return False
        if self.avec_heure:
            return self.echeance < maintenant
        return self.echeance.date() < maintenant.date()

    def pour_aujourdhui(self, maintenant):
        """À faire aujourd'hui, ou déjà en retard."""
        return not self.faite and self.echeance is not None and self.echeance.date() <= maintenant.date()

    def quand(self, maintenant=None):
        """« aujourd'hui à 14:00 », « demain », « vendredi 4 déc. », « 4 déc. 2027 » (vide sans échéance)."""
        if self.echeance is None:
            return ""
        maintenant = maintenant or datetime.datetime.now()
        ecart = (self.echeance.date() - maintenant.date()).days
        if ecart == 0:
            jour = "aujourd'hui"
        elif ecart == 1:
            jour = "demain"
        elif ecart == -1:
            jour = "hier"
        elif 1 < ecart < 7:
            jour = JOURS[self.echeance.weekday()]
        else:
            jour = f"{JOURS[self.echeance.weekday()]} {self.echeance.day} {MOIS_AFFICHES[self.echeance.month - 1]}"
            if self.echeance.year != maintenant.year:
                jour += f" {self.echeance.year}"
        return jour + (f" à {self.echeance.hour}:{self.echeance.minute:02d}" if self.avec_heure else "")

    def pour_application(self, maintenant):
        return {"id": self.ident, "texte": self.texte, "echeance": echeance_en_texte(self.echeance, self.avec_heure),
                "quand": self.quand(maintenant), "faite": self.faite, "en_retard": self.en_retard(maintenant)}

    def en_json(self):
        return {"id": self.ident, "texte": self.texte, "echeance": echeance_en_texte(self.echeance, self.avec_heure),
                "creee_le": self.creee_le, "faite_le": self.faite_le, "rappelee": self.rappelee}

    @classmethod
    def depuis_json(cls, donnees):
        if not isinstance(donnees, dict):
            return None
        texte = donnees.get("texte")
        ident = donnees.get("id")
        if not (isinstance(texte, str) and texte.strip() and isinstance(ident, str)
                and re.fullmatch(r"t[0-9a-f]{8}", ident)):
            return None
        echeance, avec_heure = lire_date(donnees.get("echeance"))
        faite_le = donnees.get("faite_le") if isinstance(donnees.get("faite_le"), str) else None
        creee_le = donnees.get("creee_le") if isinstance(donnees.get("creee_le"), str) else None
        return cls(" ".join(texte.split()), echeance, avec_heure, ident, creee_le, faite_le,
                   donnees.get("rappelee") is True)


# --- La liste -------------------------------------------------------------------------------------------

class ListeTaches:
    def __init__(self, chemin):
        self.chemin = chemin
        self.taches = []
        self.alerte = ""   # fichier illisible : dit une fois, puis la liste repart (l'ancien fichier est gardé)

    @classmethod
    def charger(cls, chemin):
        liste = cls(chemin)
        try:
            with open(chemin, "r", encoding="utf-8") as fichier:
                donnees = json.load(fichier)
        except FileNotFoundError:
            return liste
        except (OSError, ValueError):
            liste.alerte = "Ta liste de tâches était illisible : je l'ai mise de côté (taches.json.abime)."
            try:
                plateforme.remplacer(chemin, chemin + ".abime")
            except OSError:
                pass
            return liste
        brutes = donnees.get("taches") if isinstance(donnees, dict) else None
        for brute in brutes if isinstance(brutes, list) else []:
            tache = Tache.depuis_json(brute)
            if tache and all(t.ident != tache.ident for t in liste.taches):
                liste.taches.append(tache)
        liste.taches = liste.taches[:NOMBRE_MAX]
        return liste

    def sauvegarder(self):
        """Écriture sûre (fichier temporaire puis remplacement), lisible par toi seul."""
        self.purger()
        dossier = os.path.dirname(os.path.abspath(self.chemin))
        descripteur, temporaire = tempfile.mkstemp(prefix=".taches-", suffix=".tmp", dir=dossier)
        try:
            with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
                json.dump({"version": VERSION_FICHIER, "taches": [t.en_json() for t in self.taches]}, fichier,
                          ensure_ascii=False, indent=1)
            os.chmod(temporaire, 0o600)
            plateforme.remplacer(temporaire, self.chemin)
        except BaseException:
            try:
                os.remove(temporaire)
            except OSError:
                pass
            raise

    def purger(self, maintenant=None):
        """Les tâches faites depuis plus de quinze jours disparaissent."""
        limite = (maintenant or datetime.datetime.now()) - datetime.timedelta(days=GARDER_FAITES_JOURS)
        gardees = []
        for tache in self.taches:
            if tache.faite:
                try:
                    if datetime.datetime.fromisoformat(tache.faite_le) < limite:
                        continue
                except ValueError:
                    pass
            gardees.append(tache)
        self.taches = gardees

    # --- lecture ---

    def a_faire(self):
        """Les tâches à faire, dans l'ordre : celles qui ont une échéance (la plus proche d'abord), puis les autres."""
        lointain = datetime.datetime.max
        return sorted((t for t in self.taches if not t.faite),
                      key=lambda t: (t.echeance or lointain, t.creee_le))

    def faites(self):
        return sorted((t for t in self.taches if t.faite), key=lambda t: t.faite_le, reverse=True)

    def numerotees(self):
        """Ordre affiché (et numéros des commandes) : à faire, puis faites."""
        return self.a_faire() + self.faites()

    def trouver(self, ident):
        return next((t for t in self.taches if t.ident == ident), None)

    def par_numero(self, numero):
        liste = self.numerotees()
        return liste[numero - 1] if 1 <= numero <= len(liste) else None

    def chercher_texte(self, texte):
        """Les tâches à faire qui contiennent tous les mots importants de « texte » (pour « c'est fait : … »)."""
        mots = [m for m in re.findall(r"\w+", sans_accents(texte.lower())) if len(m) >= 3
                and m not in {"les", "des", "une", "pour", "que", "qui", "est", "fait", "faite", "fini", "finie"}]
        if not mots:
            return []
        return [t for t in self.a_faire() if all(m in sans_accents(t.texte.lower()) for m in mots)]

    def pour_aujourdhui(self, maintenant=None):
        maintenant = maintenant or datetime.datetime.now()
        return [t for t in self.a_faire() if t.pour_aujourdhui(maintenant)]

    def a_relancer(self, maintenant=None):
        """Tâches avec une heure, arrivées à échéance et pas encore relancées (marquées relancées ici)."""
        maintenant = maintenant or datetime.datetime.now()
        echues = [t for t in self.a_faire() if t.avec_heure and not t.rappelee and t.echeance <= maintenant]
        for tache in echues:
            tache.rappelee = True
        return echues

    def pour_application(self, maintenant=None):
        maintenant = maintenant or datetime.datetime.now()
        return [t.pour_application(maintenant) for t in self.numerotees()]

    # --- changements ---

    def ajouter(self, texte, echeance=None, avec_heure=False):
        texte = " ".join(str(texte or "").split())[:LONGUEUR_MAX]
        if not texte:
            return None
        if len(self.taches) >= NOMBRE_MAX:
            self.purger()
            if len(self.taches) >= NOMBRE_MAX:
                return None
        tache = Tache(texte, echeance, avec_heure)
        self.taches.append(tache)
        return tache

    def cocher(self, ident, faite=True):
        tache = self.trouver(ident)
        if tache:
            tache.faite_le = maintenant_iso() if faite else None
        return tache

    def supprimer(self, ident):
        tache = self.trouver(ident)
        if tache:
            self.taches.remove(tache)
        return tache

    def reporter(self, ident, echeance, avec_heure):
        tache = self.trouver(ident)
        if tache:
            tache.echeance, tache.avec_heure, tache.rappelee = echeance, avec_heure, False
        return tache


def resume_du_jour(liste, maintenant=None):
    """« 2 tâches pour aujourd'hui : … ; 1 en retard : … » (vide s'il n'y a rien)."""
    maintenant = maintenant or datetime.datetime.now()
    du_jour = [t for t in liste.pour_aujourdhui(maintenant) if not t.en_retard(maintenant)]
    retard = [t for t in liste.pour_aujourdhui(maintenant) if t.en_retard(maintenant)]
    morceaux = []
    if du_jour:
        morceaux.append(f"{len(du_jour)} pour aujourd'hui : " + ", ".join(
            t.texte + (f" ({t.echeance.hour}:{t.echeance.minute:02d})" if t.avec_heure else "") for t in du_jour))
    if retard:
        morceaux.append(f"{len(retard)} en retard : " + ", ".join(f"{t.texte} ({t.quand(maintenant)})" for t in retard))
    return ("Tâches — " + " ; ".join(morceaux) + ".") if morceaux else ""
