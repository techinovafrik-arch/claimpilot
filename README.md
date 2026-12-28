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
| `CLAIMPILOT_HANDLER_API_KEY` | — | Clé de service `X-Handler-Key` pour scripts (droits admin) |
| `CLAIMPILOT_AUTO_CREATE_SCHEMA` | auto | Tables créées au démarrage en `local-dev` ; ailleurs `alembic upgrade head` |
| `CLAIMPILOT_POLICY_FIXTURES` | auto | Contrats fictifs du pack, seulement en `local-dev` par défaut |
| `CLAIMPILOT_SMS_PROVIDER` | `simulator` | `simulator` (rien ne part, tout est journalisé) ou `disabled` |
| `CLAIMPILOT_SMS_SENDER_ID` | `ClaimPilot` | Nom d'expéditeur des SMS |
| `CLAIMPILOT_SMS_WEBHOOK_SECRET` | — | HMAC des webhooks SMS/USSD entrants (sans lui : 503) |
| `CLAIMPILOT_SMS_REMINDER_AFTER_HOURS` | `24` | Délai avant relance d'une déclaration inachevée |
| `CLAIMPILOT_TRANSCRIBER` | `none` | Transcription des notes vocales (aucun service branché) |

**Accès au back-office.** Les gestionnaires se connectent avec un compte nominatif
(`/login`) : chaque revue est signée par le compte dans le journal d'audit. Le jeton de
session vit dans un cookie httpOnly lu par le serveur Next, jamais par le JavaScript du
navigateur. Une clé de service (`X-Handler-Key`) reste possible pour les scripts. Tant
qu'aucun compte ni clé n'existe, le poste local (`local-dev`, connexion directe, sans tunnel
ni proxy) garde un accès de démarrage, qui s'arrête dès la création du premier compte.
Restent publics : `/health`, `/markets`, `/market`, `/auth/login` et les webhooks signés
(WhatsApp, SMS, USSD). Le jeton de vérification Meta est masqué dans le journal d'accès.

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
modification ou suppression. Les numéros de téléphone y sont masqués. Sous Postgres, la
migration `0002` ajoute un trigger qui refuse UPDATE / DELETE / TRUNCATE, et les écritures
sont sérialisées par un verrou consultatif (testé en CI contre un vrai Postgres).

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

## Phase 3 — canaux de repli, comptes, indicateurs, production limitée

- **Comptes gestionnaires** (`auth.py`) : mot de passe haché (scrypt), 12 caractères minimum,
  verrouillage 15 min après 5 échecs, sessions de 12 h révocables, rôles gestionnaire /
  administrateur. Premier compte : `uv run python -m claimpilot.cli create-user --email … --name … --admin`.
  Ensuite : page Administration du back-office. Mot de passe oublié :
  `.\.venv\Scripts\python.exe -m claimpilot.cli reset-password --email …`.
- **Démo assureur** (`demo.py`) : `powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1`
  recrée une base séparée `api/demo.db` (trois semaines de dossiers fictifs, dates recalées sur
  le jour) et lance l'API dessus, sans WhatsApp ni API payante quel que soit `api/.env` ; la
  commande `seed-demo` refuse toute base ou tout dossier de pièces jointes dont le nom ne
  contient pas « demo ». Scénario minuté : [docs/demo-assureur.md](docs/demo-assureur.md).
- **SMS** (`channels/sms.py`) : accusé de réception (n° de sinistre, mise en garde contre les
  arnaques) après chaque déclaration WhatsApp ; déclaration complète par SMS (même moteur que
  WhatsApp) ; relance unique des déclarations abandonnées depuis 24 h
  (`cli send-reminders`, à planifier). Textes ramenés à l'alphabet GSM-7 (1 SMS = 160
  caractères). Fournisseur interchangeable ; simulateur par défaut.
- **USSD** (`channels/ussd.py`) : menu court (type, blessés, véhicule roulant) puis suite de la
  déclaration par SMS, sans reposer ces questions ; « suivre mon dossier » donne le statut public.
- **Simulateur** : page SMS du back-office (SMS entrant, écran USSD, journal des envois).
- **Import des contrats** (`connectors/policy_import.py`) : CSV de l'assureur (modèle
  `api/samples/contrats_exemple.csv`), vérification puis import tout ou rien, réimport sans
  doublon ; page Administration ou `cli import-policies fichier.csv [--dry-run]`.
- **Indicateurs** (`/kpi`) : achèvement, abandons, durée de déclaration, part « simple »,
  escalades, délai de revue, désaccord gestionnaire / IA, montants, SMS.
- **Production** : migrations Alembic (`alembic upgrade head`), trigger d'audit Postgres,
  images Docker (`api/Dockerfile`, `web/Dockerfile`), profil `app` du docker-compose.
  Voir [docs/exploitation.md](docs/exploitation.md).
- **Conformité** : dossier de travail ARTCI à valider avec un juriste,
  [docs/conformite-artci.md](docs/conformite-artci.md).
- **Voix** : interface prête (`Transcriber`), aucun service branché tant que le test sur de
  vraies notes vocales (dioula, baoulé) n'est pas fait (protocole dans `docs/exploitation.md`).

## Phase 4 — prêt pour le pilote réel

- **Interrupteur du pilote** (`core/pilot.py`, page Administration) : coupé par défaut. Allumé,
  un dossier « simple » ET couvert reçoit tout de suite les étapes suivantes (pièces, devis,
  pas de réparation avant accord) ; aucune indemnité n'est annoncée, un gestionnaire valide
  toujours. Textes par type de sinistre dans le market pack (`fast_track_next_steps`).
  Chaque bascule est journalisée avec son auteur et son motif ; réservé aux administrateurs.
- **Suivi de l'assuré** : SMS quand un gestionnaire prend en charge (`approve`) ou clôture
  (`close`) le dossier, une seule fois chacun ; ni catégorie ni commentaire interne.
- **Satisfaction** : note de 1 à 5 demandée à la fin de la déclaration (pas quand il y a des
  blessés), visible sur le dossier et dans les indicateurs (moyenne, taux de réponse, répartition).
- **Données personnelles** (`core/privacy.py`, page Administration) : export JSON des données
  d'une personne, effacement sur demande (refusé tant qu'un dossier déclaré n'est pas clôturé),
  anonymisation automatique à l'échéance (`retention_days`, `draft_retention_days` du pack ;
  `cli purge-expired` à planifier chaque nuit). Le numéro de dossier et les statistiques restent.
- Migration `0003` (`app_settings`, colonnes `csat_score`, `csat_at`, `anonymized_at`).
  Base locale créée avant Alembic : `alembic stamp 0002` puis `alembic upgrade head`.
