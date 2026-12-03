# Mises à jour d'O.V.E.R. (version DMG)

La version distribuée en DMG se met à jour avec [Sparkle](https://sparkle-project.org), le système de mises à jour le plus utilisé sur Mac hors App Store. La version App Store est mise à jour par l'App Store ; celle d'Xcode (essais) n'a pas de mises à jour.

## Comment ça marche

Sur le site, deux endroits :

- `https://iaover.fr/telechargements/` : les DMG, ceux de la page Versions (`OVER-0.1.dmg`, `OVER-0.2.dmg`…) ;
- `https://iaover.fr/telechargements/maj/` : le « flux » `appcast-macos.xml`, et son `web.config`.

Pourquoi un fichier de plus, au lieu de regarder s'il existe un `OVER-0.3.dmg` ? Une app ne peut pas lister un dossier d'un site web (et il ne faut pas qu'elle le puisse) : elle devrait deviner les noms (0.2.1 ? 0.3 ? 1.0 ?). Surtout, le flux porte la **signature** de chaque DMG, faite avec ta clé privée : sans elle, quelqu'un qui pirate le site pourrait y déposer un faux `OVER-0.3.dmg` et toutes les copies l'installeraient. Il porte aussi les nouveautés affichées, la version de macOS minimale, et c'est lui qui décide : un DMG posé dans `telechargements/` ne part chez personne tant que le flux ne l'annonce pas.

1. Chaque copie installée lit de temps en temps `https://iaover.fr/telechargements/maj/appcast-macos.xml` : la liste des versions publiées, avec pour chacune **son numéro**, l'adresse de son DMG, sa taille, sa signature et ses nouveautés. (« -macos » laisse la place aux futures versions Windows et Linux.)
2. Elle compare le numéro le plus récent du flux avec le sien (`NUMERO` dans `construire_app.sh` : 2 pour la 0.2, 3 pour la suivante…). S'il n'est pas plus grand : rien à faire.
3. S'il est plus grand, selon les réglages de l'utilisateur (Paramètres ▸ Démarrage) :
   - **par défaut, elle le signale** : la fenêtre des nouveautés avec « Installer », ou, si O.V.E.R. tourne en arrière-plan, un bouton « Version 0.3 » discret en haut de la fenêtre et dans le menu de la barre des menus ;
   - **si « La télécharger tout seul et l'installer » est coché**, elle télécharge la mise à jour en silence et l'installe quand on quitte O.V.E.R.
4. Avant d'installer, Sparkle vérifie la signature du DMG **avant même de l'ouvrir**, remplace l'application et la relance. Les données (`~/Library/Application Support/O.V.E.R.`) ne bougent pas.

Rien n'est vérifié sans l'accord de l'utilisateur : Sparkle le demande au 2ᵉ lancement, puis c'est réglable dans Paramètres ▸ Démarrage. **O.V.E.R. ▸ Rechercher les mises à jour…** vérifie à la demande.

Ce qui part vers iaover.fr : la demande du flux, avec le numéro de version d'O.V.E.R. Aucun profil du Mac, aucune donnée personnelle.

**Sécurité** : le flux et chaque DMG sont signés par ta clé privée (EdDSA), qui ne quitte jamais ton Mac. Une copie installée refuse tout fichier qui n'est pas signé par cette clé, même venant de iaover.fr ; l'application téléchargée doit en plus porter ta signature Apple (Developer ID).

> La 0.1 n'avait pas Sparkle : ceux qui l'ont doivent télécharger la 0.2 une fois depuis la page Versions. Les mises à jour automatiques marchent à partir de la 0.2.

## Une seule fois

**1. La clé.** Sur ton Mac :

```bash
bash app-mac/maj/creer_cle.sh
```

La clé privée va dans ton trousseau, la clé publique dans `app-mac/maj/cle_publique.txt` (rien de secret : elle va dans l'application et sur GitHub). **Fais la sauvegarde que le script t'indique** et range-la hors du Mac : sans cette clé, plus aucune copie installée ne pourra se mettre à jour.

**2. Le dossier du flux.** Crée le dossier `maj` dans `telechargements` sur le site, et mets-y le `web.config` (`publier_app.sh` le copie dans `app-mac/build/maj/` avec le reste) : le flux n'y est jamais gardé en cache et le dossier ne se liste pas. Si `telechargements` fait partie du projet du site, ajoute-les au projet pour qu'ils partent avec chaque mise en ligne.

> ⚠️ L'adresse du flux est écrite dans chaque application publiée : une fois la 0.2 distribuée, ne la change plus. Elle se règle dans `app-mac/maj/sparkle.sh` (`MAJ_FLUX`).

## À chaque nouvelle version

1. Dans `app-mac/construire_app.sh` : `VERSION` (ex. `0.3`) et `NUMERO` **+1** (ex. `3`) ; `VERSION` aussi dans `identite.py`. C'est `NUMERO` que les applications comparent : il doit toujours augmenter.
2. Les nouveautés dans `app-mac/maj/notes/<version>.html` (un simple morceau de HTML, voir `0.2.html`).
3. `bash app-mac/emballer.sh`, puis `IDENTITE="Developer ID Application: …" bash app-mac/publier_app.sh`. La dernière étape range dans `app-mac/build/maj/` tout ce qu'il faut envoyer : le DMG, le flux signé (qui annonce toutes les versions du dossier) et le `web.config`. Le `.html` y reste : ses notes sont déjà dans le flux. **Garde ce dossier** d'une version à l'autre.
4. Mets le DMG dans `telechargements/`, puis `appcast-macos.xml` dans `telechargements/maj/` **en dernier** (tant qu'il n'est pas en ligne, aucune copie ne voit la nouvelle version). Transfert **en mode binaire** (FileZilla ▸ Transfert ▸ Type de transfert ▸ Binaire), et n'ouvre jamais `appcast-macos.xml` dans un éditeur : une seule fin de ligne changée et sa signature ne vaut plus rien (les copies installées refuseraient alors toutes les mises à jour).
5. `bash app-mac/maj/verifier_en_ligne.sh` : compare ce que le site donne vraiment avec tes fichiers (flux à l'octet près, DMG à la bonne taille, bon type).
6. Sur la page Versions, le lien de téléchargement vers le nouveau DMG (pour les nouveaux utilisateurs).

Corriger seulement les nouveautés après coup : `REPRENDRE=maj IDENTITE="…" bash app-mac/publier_app.sh`, puis renvoyer `appcast-macos.xml`.

## Fichiers

| Fichier | Rôle |
|---|---|
| `sparkle.sh` | réglages communs (adresse du flux, nom de la clé) et préparation de Sparkle (`dependances/sparkle.txt` : version et empreinte figées) |
| `creer_cle.sh` | crée la clé une fois, écrit la clé publique |
| `cle_publique.txt` | la clé publique (créée par `creer_cle.sh`) |
| `notes/` | les nouveautés de chaque version |
| `web.config` | la configuration IIS du dossier `telechargements/maj/` |
| `verifier_en_ligne.sh` | vérifie le site après l'envoi |
| `../OVER/MisesAJour.swift` | le côté application (menu, réglages, rappel discret quand une version attend) |
