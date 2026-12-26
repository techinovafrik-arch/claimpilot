# Démo assureur — rendez-vous de 30 minutes

Objectif du rendez-vous : obtenir l'accord pour un **pilote limité** (un produit auto, une
agence ou un portefeuille, 3 mois), pas vendre une plateforme complète.

| Temps | Partie | Support |
|---|---|---|
| 0–5 min | Le problème, vu de chez l'assureur | Deck, diapositives 1 à 4 |
| 5–20 min | Démo en direct | Back-office + simulateur |
| 20–27 min | Questions (sécurité, ARTCI, coûts, intégration) | Deck + réponses ci-dessous |
| 27–30 min | Proposition de pilote et prochaine étape | Deck (fin), puis la fiche à laisser |

## Avant le rendez-vous (la veille et le matin)

1. **Le matin même**, recréer la démo (les dates sont recalées sur le jour) :
   arrêter l'API habituelle, puis dans un terminal PowerShell, depuis le dossier
   `claimpilot` : `powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1`
   (l'autorisation ne vaut que pour ce lancement). Taper le mot de passe du compte
   `demo@claimpilot.local` quand il est demandé. Laisser cette fenêtre ouverte.
2. Lancer le back-office comme d'habitude (Node 24 portable, `npm.cmd run start` dans `web`).
3. Se connecter sur http://localhost:3000 avec `demo@claimpilot.local`.
4. Ouvrir à l'avance, dans des onglets : File, Indicateurs (30 jours), Démo, SMS, Administration.
5. Couper les notifications, brancher le chargeur, tester le partage d'écran.
6. Plan B : captures d'écran des 5 pages (au cas où l'ordinateur ou le réseau lâche).

Tout ce qui est montré est **fictif** : noms, numéros, plaques, contrats. Le dire dès le début.

## Démo en direct (15 minutes)

### 1. La déclaration côté assuré — 4 min (onglet Démo)

Message clé : *l'assuré déclare depuis son téléphone, en français courant, à toute heure,
sans application à installer.*

- Choisir « Client démo (contrat actif) », puis taper dans l'ordre (répété le 26/12/2026,
  10 messages, environ 3 minutes) :

  | Le bot demande | Taper |
  |---|---|
  | (premier message) | `Bonjour` |
  | Est-ce bien le véhicule 1234AB01 ? | `oui` |
  | Racontez ce qui s'est passé | `Un taxi m'a accroché au carrefour de la Riviera hier vers 18h, on a fait un constat` |
  | Où l'accident s'est-il produit ? | `Cocody Riviera 2, au carrefour de la pharmacie` |
  | Des blessés ? | `non` |
  | Un autre véhicule impliqué ? | `oui` |
  | Son immatriculation ? | `4521 HK 01` |
  | Constat ou PV ? | `oui` |
  | Le véhicule roule-t-il ? | `oui` |
  | Photos | `pas de photo` |
  | Tout est correct ? | `oui` |
  | Satisfaction (1 à 5) | `5` |

- Montrer : le contrat retrouvé par le seul numéro de téléphone, « hier vers 18h » compris
  comme une date, le récapitulatif à valider, le **numéro de dossier** donné tout de suite.
- Puis « Voir le dossier » : couverture vérifiée (garantie, franchise de 50 000 F CFA),
  conversation complète, note de satisfaction. Sans photo, l'outil le classe « Complexe » :
  *il ne devine pas les dégâts, il passe la main à un gestionnaire.*
- À dire : en vrai, la même conversation se fait sur **WhatsApp**, avec photos, attestation
  et constat ; et par **SMS / USSD** pour les téléphones simples (onglet SMS).

### 2. Le dossier côté gestionnaire — 4 min (onglet File, puis un dossier)

Message clé : *le gestionnaire reçoit un dossier complet et trié, il garde la décision.*

- Le dossier qu'on vient de créer est dans la file : catégorie proposée, gravité,
  couverture vérifiée contre le contrat, franchise, raisons en clair.
- Ouvrir un dossier **« fraude potentielle »** : signaux expliqués (photo déjà utilisée,
  contrat tout récent, récit incohérent…). Insister : *l'outil signale, il n'accuse pas ;
  un humain tranche*.
- Valider ou reclasser un dossier avec un commentaire : la décision est **tracée au nom du
  gestionnaire**, et l'assuré reçoit un SMS de suivi (onglet SMS, journal).

### 3. Le pilotage — 4 min (onglet Indicateurs)

Message clé : *l'assureur voit ce qui se passe, chiffres à l'appui.*

- Achèvement des déclarations, durée médiane, délai de prise en charge, part de dossiers
  simples, désaccords gestionnaire / outil, satisfaction, SMS envoyés.
- Ces chiffres sont ceux de la démo (trois semaines simulées). **Pendant le pilote, ce
  sont eux qu'on mesurera ensemble** pour décider de la suite.

### 4. Les garde-fous — 3 min (onglet Administration)

Message clé : *l'assureur garde la main, et la conformité est prévue dès le départ.*

- **Interrupteur du pilote** : la voie rapide (envoi immédiat des étapes suivantes aux
  dossiers simples et couverts, sans jamais annoncer d'indemnité) se coupe en un clic.
- Comptes nominatifs, rôles, journal d'audit infalsifiable (chaîne de hachage).
- **Données personnelles (ARTCI)** : export des données d'une personne, effacement sur
  demande, durées de conservation appliquées automatiquement, hébergement à Abidjan prévu.

## Questions probables

| Question | Réponse courte |
|---|---|
| Et si l'outil se trompe ? | Il ne décide pas : il trie et explique. Chaque dossier est validé par un gestionnaire ; les désaccords sont mesurés. |
| Fraude : vous accusez nos clients ? | Non : des signaux expliqués, pour orienter l'enquête. Jamais montrés à l'assuré. |
| Où sont les données ? | Hébergement en Côte d'Ivoire prévu ; déclaration ARTCI avant le pilote ; pas de transfert hors CI sans autorisation. |
| Intégration avec notre SI ? | Au départ, un simple fichier des contrats (CSV). Le connecteur direct vient après le pilote. |
| Les clients sans smartphone ? | SMS et USSD, même parcours. |
| Les langues locales, les vocaux ? | Français aujourd'hui. Les notes vocales en dioula / baoulé seront testées sur de vrais enregistrements avant d'être promises. |
| Combien ça coûte ? | Pilote à conditions réduites ; tarif final à discuter selon le périmètre et le volume de dossiers. |

Ne pas promettre : de délais d'indemnisation, de taux de fraude évitée, ni de langues ou
d'intégrations non encore testées.

## Supports

- Deck (10 diapositives, notes de l'orateur incluses) : https://claude.ai/artifact/Qn1MNu4gByyetDvimMMRNK
  — Partager › Exporter en PDF ou PowerPoint.
- Fiche d'une page à laisser : https://claude.ai/artifact/EpqS5yBJQhCoexs3srAj3R — export PDF.
- Avant le rendez-vous, remplacer les passages entre crochets : nom de l'assureur, date,
  contact, nombre de gestionnaires, objectifs.

## Après le rendez-vous

- Envoyer la fiche récapitulative (une page) et le deck en PDF le jour même.
- Proposer une date pour cadrer le pilote : produit, agence, volume, interlocuteurs.
- Revenir à la base de travail : Ctrl+C dans la fenêtre de démo, puis relancer l'API normale.
