# ClaimPilot

Agent de déclaration (FNOL) et de triage des sinistres auto.
Pilote : **Côte d'Ivoire (zone CIMA)**, WhatsApp d'abord. Version européenne prête via le market pack `eu_fr`.

## Structure

```
api/    FastAPI + SQLAlchemy — cœur agnostique, market packs, connecteurs, audit
web/    Next.js — back-office gestionnaires (file des sinistres)
infra/  docker-compose (Postgres, MinIO) pour le dev complet
```

## Démarrer

```powershell
cd api
python -m uv sync
python -m uv run pytest -q
python -m uv run uvicorn claimpilot.main:create_app --factory --reload
```

Le web demande Node 20.9 à 26 (version de référence : `web/.nvmrc`, 24.22.3). Node 27 alpha fait
échouer Next.js (`rawHeaders.hasOwnProperty is not a function`). Sur ce poste, un Node 24 portable
est dans `C:\Users\bouya\tools\node-v24.22.3-win-x64` : le mettre en tête du PATH de la session.

```powershell
$env:Path = "C:\Users\bouya\tools\node-v24.22.3-win-x64;" + $env:Path
cd web
copy .env.example .env.local
npm install
npm run dev
```

Back-office : http://localhost:3000 — API : http://localhost:8000/docs

## Configuration (variables `CLAIMPILOT_*`)

| Variable | Défaut | Rôle |
|---|---|---|
| `CLAIMPILOT_MARKET` | `cima_ci` | Market pack actif |
| `CLAIMPILOT_DATABASE_URL` | `sqlite:///./claimpilot.db` | Base (Postgres en déploiement) |
| `CLAIMPILOT_HOSTING_REGION` | `local-dev` | Région d'hébergement effective |
| `CLAIMPILOT_STRICT_HOSTING` | `false` | Refuser de démarrer hors des régions autorisées par le marché |
| `CLAIMPILOT_STORAGE_DIR` | `./storage` | Pièces jointes (stockage local) |
| `CLAIMPILOT_EXTRACTOR` | `rules` | `rules` (hors ligne) ou `claude` (API Claude, repli sur les règles) |
| `CLAIMPILOT_ANTHROPIC_MODEL` | `claude-opus-5-5` | Modèle d'extraction |
| `CLAIMPILOT_ANTHROPIC_EFFORT` | `low` | Effort du modèle |
| `CLAIMPILOT_WHATSAPP_VERIFY_TOKEN` | — | Jeton de vérification du webhook Meta |
| `CLAIMPILOT_WHATSAPP_APP_SECRET` | — | Vérifie la signature `X-Hub-Signature-256` (sans lui : 503) |
| `CLAIMPILOT_WHATSAPP_ACCESS_TOKEN` | — | Envoi des réponses / téléchargement des médias |
| `CLAIMPILOT_WHATSAPP_PHONE_NUMBER_ID` | — | Numéro WhatsApp Business |
| `CLAIMPILOT_ENABLE_DEV_CHAT` | auto | `/dev/chat` actif seulement en `local-dev` par défaut |
| `CLAIMPILOT_VISION` | `none` | `none` (pièces vues par un gestionnaire) ou `claude` (photos, attestation, PV) |
| `CLAIMPILOT_VISION_EFFORT` | `medium` | Effort du modèle pour la vision |
| `CLAIMPILOT_HANDLER_API_KEY` | — | Clé `X-Handler-Key` du back-office (voir ci-dessous) |

**Accès au back-office.** Les routes qui exposent des données ou agissent sur les dossiers
(`/claims…`, `/policies/lookup`, `/audit/verify`, `/dev/chat`) exigent l'en-tête
`X-Handler-Key`. Sans clé configurée, elles ne répondent qu'en `local-dev` et à une connexion
directe depuis le poste : une requête arrivée par un tunnel ou un proxy est refusée (401).
Restent publics : `/health`, `/markets`, `/market` et le webhook WhatsApp (signé par Meta).
Côté web, `CLAIMPILOT_HANDLER_KEY` (même valeur, dans `web/.env.local`) est lu par le serveur
Next et ajouté à chaque appel, jamais envoyé au navigateur. Le jeton de vérification Meta est
masqué dans le journal d'accès.

Identifiants Claude (si `EXTRACTOR=claude`) : `ant auth login` en local, ou `ANTHROPIC_API_KEY`
sur un serveur. Les secrets WhatsApp vont dans `api/.env` (non versionné), jamais dans le code.

## Market packs

Un pays = un dossier `api/src/claimpilot/markets/packs/<code>/` :

- `market.yaml` — réglementation, langues, canaux, devise, format téléphone, protection des données,
  seuils d'escalade, garanties, mention de transparence IA. Validé strictement au chargement.
- `fixtures/policies.json` — polices fictives pour le connecteur mock (optionnel).

Ajouter un pays ne demande aucune modification du cœur ; les tests valident automatiquement chaque pack.

> ⚠️ Les éléments réglementaires des packs (Code CIMA, loi 2013-450 / ARTCI, seuils) sont des
> valeurs de travail à faire valider par un juriste local avant tout pilote.

## Journal d'audit

`audit_events` est en ajout seul et chaîné par SHA-256 : `GET /audit/verify` détecte toute
modification ou suppression. Les numéros de téléphone y sont masqués.
À faire avant production : trigger Postgres anti-UPDATE/DELETE + verrou d'écriture.

## Phase 1 — déclaration par chat

- **Moteur FNOL** (`core/fnol.py`) : machine à états persistée (reprise après coupure),
  identification du contrat (téléphone WhatsApp, plaque, n° de police, photo d'attestation),
  récit libre, questions manquantes uniquement, photos, récapitulatif, n° de sinistre.
- **Le modèle extrait, le code décide** : l'ordre des questions, l'escalade et l'envoi sont
  déterministes ; `ClaudeExtractor` ne produit que des faits typés (sortie JSON structurée).
- **Sécurité des personnes** : blessés → numéros d'urgence du pack + escalade prioritaire.
- **« conseiller »** à tout moment → passage à un humain (statut escaladé).
- Alertes : contrat non en vigueur, déclaration possiblement tardive (délai CIMA), heure inconnue.
- **WhatsApp** : `GET/POST /webhooks/whatsapp` (signature vérifiée, dédoublonnage par `wamid`).
- **Démo** : http://localhost:3000/demo (via `POST /dev/chat`) ; détail : `/claims/{id}`.
- Notes vocales : pas encore transcrites (l'assuré est invité à écrire).

## Phase 2 — couverture, triage, fraude, vision

- **Type de sinistre** déduit du récit (collision, vol, incendie, bris de glace, vandalisme,
  événement naturel), sinon demandé par un menu 1–7 en fin de questions.
- **Couverture** (`core/coverage.py`) : règles déterministes contrat × type × tiers × blessés →
  couvert / partiel / non couvert / à vérifier, garanties mobilisables (RC, DR, IC…), pièces à
  obtenir (constat, PV, plainte), indemnité indicative (plafond et franchise).
- **Signaux** (`core/checks.py`) : souscription récente, fin de contrat proche, déclaration
  tardive, photo déjà utilisée dans un autre dossier, sinistres fréquents, attestation ou PV
  incohérents, dégâts incohérents avec le récit. Score = 1 − Π(1 − poids). Jamais montré à l'assuré.
- **Vision** (`core/vision.py`, `CLAIMPILOT_VISION=claude`) : estimation des dégâts aux prix
  locaux, lecture de l'attestation et du PV/constat (relevés gardés dans les métadonnées).
- **Triage** (`core/triage.py`) : prioritaire (blessés) › fraude potentielle (score ≥ seuil du
  pack) › complexe (couverture incertaine, tiers sans constat, montant ≥ seuil, véhicule immobilisé,
  photo absente ou analyse peu fiable…) › simple. Chaque décision est conservée et auditée.
- **File des gestionnaires** : `GET /claims?view=queue` (non validés d'abord, puis par
  catégorie), `POST /claims/{id}/review` (valider, reclasser, clôturer ; commentaire obligatoire
  pour reclasser ou clôturer), `POST /claims/{id}/triage` (relancer). Back-office : http://localhost:3000.
- **Banc d'évaluation** : sinistres simulés à Abidjan (gbaka, woro-woro, taxis, quartiers),
  déroulés dans le vrai parcours de conversation puis triés :

  ```powershell
  cd api; uv run python -m claimpilot.eval.run -n 300
  ```

  `--extractor claude` appelle l'API à chaque message (payant). La vision y est simulée et
  « parfaite » : le banc vérifie l'extraction et les règles, pas la qualité de l'analyse photo,
  qui devra être mesurée sur de vraies photos du pilote.
