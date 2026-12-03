# -*- coding: utf-8 -*-
"""
Documents d'O.V.E.R. — lire un fichier que tu lui donnes (PDF, Word, texte…) et répondre dessus.

Dans l'application, tu glisses le fichier dans la discussion (ou trombone, ⌘O) : l'application en tire le
texte avec les outils de macOS (PDFKit pour les PDF, et le lecteur de texte de macOS pour Word, RTF, ODT,
HTML…), le range dans import/document.txt (dans tes données, lisible par toi seul) et le moteur le lit là.
Dans le Terminal : /lire chemin/du/fichier (texte, Markdown, CSV, HTML ; Word, RTF et ODT avec textutil
de macOS ; pas de PDF).

Le modèle n'a qu'une petite mémoire de travail (4 096 tokens, consigne comprise) :
  - une question : seuls les passages qui en parlent lui sont donnés (choisis par les mots qu'ils partagent
    avec la question) ;
  - « résume-le » : un document court est lu d'un coup ; un long est lu par morceaux (un résumé par
    morceau, puis le résumé des résumés) : c'est plus long, et on peut l'arrêter (⌘.).

Le document reste ouvert jusqu'à ce que tu en ouvres un autre, que tu le fermes (/document fermer) ou que
tu changes de conversation. Son texte n'est jamais envoyé ailleurs et n'est pas gardé dans la conversation.
"""

import html
import math
import os
import re
import subprocess
import unicodedata

import plateforme

TAILLE_MAX_FICHIER = 50 * 1024 * 1024   # octets
TEXTE_MAX = 2_000_000                   # caractères gardés au plus (au-delà : la suite est ignorée, et c'est dit)
CARACTERES_PAR_TOKEN = 3.5              # en français, à peu près : sert à découper sans tout compter
TAILLE_PASSAGE = 1100                   # caractères par passage (questions)
TAILLE_MORCEAU = 4200                   # caractères par morceau (résumé d'un long document)
PASSAGES_MAX = 4                        # passages joints à une question, au plus (les plus pertinents)
EXTENSIONS_TEXTE = {".txt", ".md", ".markdown", ".csv", ".tsv", ".log", ".json", ".xml", ".yaml", ".yml", ".ini",
                    ".py", ".swift", ".js", ".sh", ".tex", ".srt"}
EXTENSIONS_HTML = {".html", ".htm"}
EXTENSIONS_TEXTUTIL = {".rtf", ".rtfd", ".doc", ".docx", ".odt", ".webarchive", ".wordml"}

MOTS_VIDES = set("""
le la les un une des du de d l au aux et ou mais donc or ni car que qui quoi dont ou ce cet cette ces se sa son ses
leur leurs mon ma mes ton ta tes notre nos votre vos il elle ils elles on je tu nous vous me te lui y en ne pas plus
est sont etre ete avoir a ai as avons avez ont fait faire dans sur sous par pour avec sans entre vers chez comme
quel quelle quels quelles comment pourquoi combien quand est-ce c dit dis moi stp document fichier texte pdf
parle parler peux veux sais savoir trouve trouver explique donne rapport selon
""".split())


class ErreurDocument(Exception):
    pass


def sans_accents(texte):
    return "".join(c for c in unicodedata.normalize("NFD", texte) if unicodedata.category(c) != "Mn")


def mots(texte):
    """Les mots qui comptent (sans accents, en minuscules, sans les mots vides ni les mots de 2 lettres)."""
    return [m for m in re.findall(r"[a-z0-9]+", sans_accents(texte.lower())) if len(m) > 2 and m not in MOTS_VIDES]


def nettoyer(texte):
    """Espaces et lignes vides en trop, caractères de contrôle, mots coupés en fin de ligne (« docu-\\nment »)."""
    texte = texte.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").replace("\x0c", "\n\n")
    texte = re.sub(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", "", texte)
    texte = re.sub(r"(\w)-\n(\w)", r"\1\2", texte)
    texte = re.sub(r"[ \t]+", " ", texte)
    texte = re.sub(r" *\n *", "\n", texte)
    return re.sub(r"\n{3,}", "\n\n", texte).strip()


def texte_html(source):
    source = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", source)
    source = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", source)
    return html.unescape(re.sub(r"<[^>]+>", " ", source))


def lire_fichier(chemin):
    """Le texte d'un fichier (pour le Terminal, ou le texte déjà tiré par l'application). Lève ErreurDocument."""
    if not os.path.isfile(chemin):
        raise ErreurDocument("fichier introuvable")
    if os.path.getsize(chemin) > TAILLE_MAX_FICHIER:
        raise ErreurDocument(f"fichier trop gros (plus de {TAILLE_MAX_FICHIER // (1024 * 1024)} Mo)")
    extension = os.path.splitext(chemin)[1].lower()
    if extension == ".pdf":
        raise ErreurDocument("les PDF se lisent dans l'application O.V.E.R. (glisse-le dans la discussion)")
    if extension in EXTENSIONS_TEXTUTIL:
        if not plateforme.SUR_MAC or not os.path.exists("/usr/bin/textutil"):
            raise ErreurDocument("ce format se lit dans l'application O.V.E.R.")
        try:
            sortie = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", chemin],
                                    capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as erreur:
            raise ErreurDocument(f"lecture impossible ({erreur})")
        if sortie.returncode != 0:
            raise ErreurDocument("format illisible")
        return nettoyer(sortie.stdout.decode("utf-8", "replace"))
    if extension not in EXTENSIONS_TEXTE | EXTENSIONS_HTML and extension:
        raise ErreurDocument(f"je ne sais pas lire les fichiers « {extension} »")
    with open(chemin, "rb") as fichier:
        brut = fichier.read()
    if b"\x00" in brut[:4096] and not brut.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ErreurDocument("ce fichier n'est pas du texte")
    for codage in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        if codage == "utf-16" and not brut.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        try:
            texte = brut.decode(codage)
            break
        except UnicodeDecodeError:
            continue
    return nettoyer(texte_html(texte) if extension in EXTENSIONS_HTML else texte)


def decouper(texte, taille):
    """Morceaux d'environ « taille » caractères, coupés entre deux paragraphes (ou deux phrases) si possible."""
    morceaux, courant = [], ""
    for paragraphe in re.split(r"\n\s*\n", texte):
        paragraphe = paragraphe.strip()
        if not paragraphe:
            continue
        while len(paragraphe) > taille:   # paragraphe géant : coupé aux phrases, sinon brutalement
            coupe = max(paragraphe.rfind(". ", 0, taille), paragraphe.rfind("\n", 0, taille))
            coupe = coupe + 1 if coupe > taille // 3 else taille
            if courant:
                morceaux.append(courant)
                courant = ""
            morceaux.append(paragraphe[:coupe].strip())
            paragraphe = paragraphe[coupe:].strip()
        if courant and len(courant) + len(paragraphe) + 2 > taille:
            morceaux.append(courant)
            courant = ""
        courant = f"{courant}\n\n{paragraphe}" if courant else paragraphe
    if courant:
        morceaux.append(courant)
    return morceaux


class Document:
    def __init__(self, nom, texte, pages=0):
        self.nom = nom
        self.tronque = len(texte) > TEXTE_MAX
        self.texte = texte[:TEXTE_MAX]
        self.pages = pages
        self.passages = decouper(self.texte, TAILLE_PASSAGE)
        self._mots_passages = [mots(p) for p in self.passages]
        # pour chaque mot, dans combien de passages il apparaît (les mots rares comptent plus)
        self._frequence = {}
        for liste in self._mots_passages:
            for mot in set(liste):
                self._frequence[mot] = self._frequence.get(mot, 0) + 1

    @property
    def nb_mots(self):
        return len(self.texte.split())

    def tokens_estimes(self):
        return int(len(self.texte) / CARACTERES_PAR_TOKEN)

    def description(self):
        """« 12 pages, environ 4 300 mots »."""
        morceaux = []
        if self.pages:
            morceaux.append(f"{self.pages} page{'s' if self.pages > 1 else ''}")
        morceaux.append(f"environ {format(self.nb_mots, ',').replace(',', ' ')} mots")
        return ", ".join(morceaux)

    def score(self, numero, mots_question):
        """Pertinence d'un passage pour une question : les mots partagés, pondérés par leur rareté."""
        total = len(self.passages)
        liste = self._mots_passages[numero]
        if not liste:
            return 0.0
        score = 0.0
        for mot in set(mots_question):
            presents = liste.count(mot)
            if presents:
                rarete = math.log(1 + total / self._frequence.get(mot, 1))
                score += rarete * (1 + math.log(presents))
        return score

    def passages_pertinents(self, question, taille_max):
        """Les passages qui parlent de la question, dans l'ordre du document, en tout « taille_max » caractères
        au plus. Liste vide si aucun passage ne partage de mot avec la question."""
        mots_question = mots(question)
        if not mots_question:
            return []
        notes = sorted(((self.score(n, mots_question), n) for n in range(len(self.passages))), reverse=True)
        meilleure = notes[0][0] if notes else 0
        choisis, taille = [], 0
        for note, numero in notes:
            # les passages nettement moins pertinents que le meilleur n'apportent que du bruit (et du temps)
            if note <= 0 or note < meilleure * 0.5 or len(choisis) >= PASSAGES_MAX:
                break
            longueur = len(self.passages[numero]) + 2
            if taille + longueur > taille_max:
                continue
            choisis.append(numero)
            taille += longueur
        return [self.passages[n] for n in sorted(choisis)]

    def morceaux_pour_resume(self):
        return decouper(self.texte, TAILLE_MORCEAU)


MOTIF_RESUME = re.compile(
    r"\b(r[ée]sum[ée]s?|r[ée]sumer|synth[èe]se|synth[ée]tise|en bref|points? (?:cl[ée]s|importants?|essentiels?)"
    r"|de quoi (?:il |ça |ca |ce document |ce fichier |ce texte |le document )?(?:parle|traite)|l'essentiel"
    r"|grandes lignes)\b", re.IGNORECASE)
MOTIF_PARLE_DU_DOCUMENT = re.compile(
    r"\b(document|fichier|pdf|texte|rapport|contrat|article|dedans|ce qu'il dit|selon lui|d'apr[èe]s lui"
    r"|page|chapitre|paragraphe|section|annexe|tableau)\b", re.IGNORECASE)


def est_demande_de_resume(texte):
    return bool(MOTIF_RESUME.search(texte))


def parle_du_document(texte):
    return bool(MOTIF_PARLE_DU_DOCUMENT.search(texte))
