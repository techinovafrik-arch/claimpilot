# Conformité données personnelles — pilote Côte d'Ivoire (ARTCI)

> Document de travail préparé par l'équipe produit. **Il ne remplace pas l'avis d'un juriste
> ivoirien** : chaque point marqué « à valider » doit l'être avant le premier assuré réel.
> Cadre : loi n° 2013-450 relative à la protection des données à caractère personnel,
> autorité de contrôle : ARTCI.

## 1. Qui est responsable de quoi

| Rôle | Qui | Conséquence |
|---|---|---|
| Responsable de traitement | L'assureur pilote | Il dépose la déclaration / demande d'autorisation auprès de l'ARTCI, informe les assurés et répond à leurs demandes. |
| Sous-traitant | L'éditeur de ClaimPilot | Contrat de sous-traitance (sécurité, confidentialité, sous-traitants ultérieurs, fin de contrat). |
| Sous-traitants ultérieurs | Meta (WhatsApp), fournisseur SMS/USSD, hébergeur, Anthropic (si `extractor=claude` ou `vision=claude`) | À lister dans le dossier ARTCI et dans le contrat ; voir §4 pour les transferts hors du pays. |

## 2. Description du traitement (à reprendre dans le formulaire ARTCI)

- **Finalité** : recevoir les déclarations de sinistres automobiles, les compléter, proposer un
  premier tri (simple / complexe / prioritaire / fraude potentielle) à un gestionnaire humain.
  Aucune décision d'indemnisation n'est prise automatiquement : un gestionnaire valide,
  reclasse ou clôture chaque dossier (`/claims/{id}/review`, journalisé à son nom).
- **Personnes concernées** : assurés, conducteurs, tiers impliqués, témoins.
- **Données** :
  - identification : nom, numéro de téléphone, numéro de contrat, immatriculations ;
  - sinistre : date, lieu (texte, position GPS si partagée), circonstances, photos, documents
    (attestation, constat, PV) ;
  - **données de santé** : présence de blessés (oui / non). Aucune description médicale n'est
    demandée. Donnée sensible : **régime d'autorisation probable — à valider** ;
  - suspicion de fraude (score, signaux) : interne à l'assureur, jamais communiquée à l'assuré
    (le menu USSD « suivre mon dossier » ne montre que le statut public).
- **Canaux** : WhatsApp, SMS, USSD, back-office web.
- **Durée de conservation** : paramètre `retention_days` du market pack (3 650 jours, soit
  10 ans, valeur provisoire — **à valider**) ; déclarations jamais envoyées :
  `draft_retention_days` (90 jours). Anonymisation automatique à l'échéance :
  `cli purge-expired`, à planifier chaque nuit (ou bouton dans Administration).

## 3. Mesures de sécurité déjà en place (à joindre au dossier)

| Mesure | Où |
|---|---|
| Comptes nominatifs, mots de passe hachés (scrypt), verrouillage après 5 échecs, sessions de 12 h révocables | `api/src/claimpilot/auth.py` |
| Rôles gestionnaire / administrateur ; désactivation d'un compte = sessions révoquées | `/admin/users` |
| Journal d'audit chaîné (SHA-256), vérifiable (`/audit/verify`) ; sous Postgres, UPDATE / DELETE / TRUNCATE refusés par la base | `audit.py`, migration `0002` |
| Numéros de téléphone masqués dans le journal d'audit | `mask_phone` |
| Webhooks signés (WhatsApp : signature Meta ; SMS/USSD : HMAC partagé) | `main.py` |
| Secrets hors du code (`api/.env`, gestionnaire de secrets en production) | `.gitignore`, `Dockerfile` |
| Contrats fictifs et chat de démo désactivés hors poste de développement | `policy_fixtures`, `enable_dev_chat` |
| Mention d'information envoyée au premier message, transfert vers un humain à tout moment (« conseiller ») | market pack `transparency_notice`, `handoff_keywords` |

## 4. Hébergement et transferts hors de Côte d'Ivoire

- Le market pack n'autorise que `ci-abidjan` (`allowed_hosting_regions`). Démarrer avec
  `CLAIMPILOT_STRICT_HOSTING=true` en production : l'API refuse alors de démarrer ailleurs.
- **Transferts à déclarer** (`cross_border_transfer: requires_authority_authorization`) :
  - WhatsApp (Meta) : les messages transitent par les serveurs de Meta ;
  - Anthropic (États-Unis) si `extractor=claude` ou `vision=claude` : texte des messages,
    photos et documents envoyés pour extraction. Sans autorisation, garder `extractor=rules`
    et `vision=none` (tout part alors en revue humaine) ;
  - le fournisseur SMS/USSD s'il n'est pas hébergé dans le pays.
- **À valider** : forme de l'autorisation de transfert, garanties contractuelles exigées,
  position de l'ARTCI sur l'IA générative.

## 5. Droits des personnes

| Droit | Comment aujourd'hui | Reste à faire |
|---|---|---|
| Information | Mention envoyée au premier message (texte du market pack) | Faire valider le texte ; ajouter le lien vers la politique de l'assureur |
| Accès / rectification | Le gestionnaire voit et corrige le dossier | Procédure écrite chez l'assureur (délai de réponse) |
| Accès (copie) | Export JSON des données d'une personne (Administration), journalisé | Exclut score de fraude et signaux : **à valider** avec le juriste |
| Opposition / effacement | Anonymisation sur demande (Administration), motif obligatoire, refusée tant qu'un dossier déclaré n'est pas clôturé | Délai de réponse à fixer dans la procédure de l'assureur |
| Intervention humaine | Toujours possible (« conseiller ») ; aucune décision automatique | — |

## 6. Avant le premier assuré réel

- [ ] Avis du juriste sur le régime (déclaration ou autorisation) et dépôt auprès de l'ARTCI
- [ ] Contrat de sous-traitance assureur ↔ éditeur, liste des sous-traitants ultérieurs
- [ ] Autorisation de transfert pour Meta / Anthropic / passerelle SMS, ou désactivation
- [ ] Hébergement à Abidjan, `CLAIMPILOT_STRICT_HOSTING=true`
- [ ] Texte de la mention d'information validé par l'assureur
- [x] Purge automatique à l'échéance de conservation, export des données d'un assuré
- [ ] Planifier `purge-expired` chaque nuit sur le serveur ; valider les durées de conservation
- [ ] Registre des incidents et procédure de notification
- [ ] Revue des comptes gestionnaires (départs, rôles) au moins une fois par mois
