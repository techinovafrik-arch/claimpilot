"""Commandes d'exploitation ClaimPilot.

    uv run python -m claimpilot.cli create-user --email awa@assureur.ci --name "Awa K." --admin
    uv run python -m claimpilot.cli reset-password --email awa@assureur.ci
    uv run python -m claimpilot.cli import-policies contrats.csv [--dry-run]
    uv run python -m claimpilot.cli send-reminders
    uv run python -m claimpilot.cli purge-expired
    uv run python -m claimpilot.cli seed-demo   (base et dossier « demo » uniquement)

Le mot de passe est demandé au clavier (jamais en argument : il resterait dans
l'historique du terminal).
"""

import argparse
import getpass
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from claimpilot.auth import PasswordPolicyError, create_user, reset_password
from claimpilot.channels.sms import SmsService, build_gateway
from claimpilot.connectors.policy_import import parse_policies_csv, store_policies
from claimpilot.core.privacy import purge_expired
from claimpilot.db import Base, make_engine, make_session_factory
from claimpilot.demo import DEMO_ADMIN_EMAIL, DemoError, seed_demo
from claimpilot.markets.base import load_market
from claimpilot.models import UserRole
from claimpilot.settings import Settings, get_settings
from claimpilot.storage import LocalFileStorage


def _session(settings: Settings) -> Session:
    engine = make_engine(settings.database_url)
    if settings.schema_auto_created:
        Base.metadata.create_all(engine)
    return make_session_factory(engine)()


def cmd_create_user(args: argparse.Namespace, settings: Settings) -> int:
    password = getpass.getpass("Mot de passe (12 caractères minimum) : ")
    if password != getpass.getpass("Confirmer : "):
        print("Les deux saisies diffèrent.", file=sys.stderr)
        return 1
    with _session(settings) as session:
        try:
            user = create_user(
                session,
                email=args.email,
                full_name=args.name,
                password=password,
                role=UserRole.ADMIN if args.admin else UserRole.HANDLER,
                created_by="cli",
            )
        except (PasswordPolicyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        session.commit()
        print(f"Compte créé : {user.email} ({user.role.value})")
    return 0


def cmd_reset_password(args: argparse.Namespace, settings: Settings) -> int:
    password = getpass.getpass("Nouveau mot de passe (12 caractères minimum) : ")
    if password != getpass.getpass("Confirmer : "):
        print("Les deux saisies diffèrent.", file=sys.stderr)
        return 1
    with _session(settings) as session:
        try:
            user = reset_password(
                session,
                email=args.email,
                new_password=password,
                reset_by="cli",
                now=datetime.now(UTC),
            )
        except (PasswordPolicyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        session.commit()
        print(f"Mot de passe changé pour {user.email}. Sessions fermées, compte déverrouillé.")
    return 0


def cmd_send_reminders(args: argparse.Namespace, settings: Settings) -> int:
    """À planifier (cron / tâche planifiée), par ex. toutes les heures."""
    market = load_market(settings.market)
    with _session(settings) as session:
        sms = SmsService(
            session,
            build_gateway(settings.sms_provider),
            sender_id=settings.sms_sender_id,
            timezone=market.timezone,
            now=lambda: datetime.now(UTC),
        )
        sent = sms.send_reminders(timedelta(hours=settings.sms_reminder_after_hours))
        session.commit()
    print(f"Relances envoyées : {sent}")
    return 0


def cmd_purge_expired(args: argparse.Namespace, settings: Settings) -> int:
    """À planifier chaque nuit : anonymise les dossiers dont la conservation est échue."""
    market = load_market(settings.market)
    with _session(settings) as session:
        result = purge_expired(
            session,
            storage=LocalFileStorage(settings.storage_dir),
            now=datetime.now(UTC),
            retention_days=market.data_protection.retention_days,
            draft_retention_days=market.data_protection.draft_retention_days,
            actor="cli",
        )
        session.commit()
    print(f"Dossiers anonymisés : {result.claims} · SMS : {result.sms} · fichiers : {result.files}")
    return 0


def cmd_import_policies(args: argparse.Namespace, settings: Settings) -> int:
    market = load_market(settings.market)
    text = Path(args.file).read_text(encoding="utf-8-sig")
    parsed = parse_policies_csv(text, market)
    for err in parsed.errors[:50]:
        print(f"ligne {err.line} : {err.message}", file=sys.stderr)
    if parsed.errors:
        print(f"{len(parsed.errors)} erreur(s) : rien n'a été importé.", file=sys.stderr)
        return 1
    print(f"{parsed.rows} ligne(s), {len(parsed.records)} contrat(s) valides.")
    if args.dry_run:
        return 0
    with _session(settings) as session:
        summary = store_policies(session, parsed.records, market, actor="cli")
        session.commit()
    print(
        f"Créés : {summary.created} · mis à jour : {summary.updated} · "
        f"inchangés : {summary.unchanged}"
    )
    return 0


def cmd_seed_demo(args: argparse.Namespace, settings: Settings) -> int:
    """Remplit une base de démonstration vide (jamais la base de travail)."""
    # Le nom de la base elle-même (fichier SQLite ou base Postgres), pas le chemin du dossier.
    db_name = re.split(r"[\\/]", settings.database_url.split("?", 1)[0])[-1].lower()
    if "demo" not in db_name:
        print(
            "Refusé : la base ne s'appelle pas « demo ». Lancer avec "
            "CLAIMPILOT_DATABASE_URL=sqlite:///./demo.db et "
            "CLAIMPILOT_STORAGE_DIR=./storage-demo (voir scripts/demo.ps1).",
            file=sys.stderr,
        )
        return 1
    # Les photos fictives ne doivent jamais se mêler aux pièces des vrais assurés.
    if "demo" not in settings.storage_dir.resolve().name.lower():
        print(
            "Refusé : le dossier des pièces jointes ne s'appelle pas « demo ». Lancer avec "
            "CLAIMPILOT_STORAGE_DIR=./storage-demo (voir scripts/demo.ps1).",
            file=sys.stderr,
        )
        return 1
    print(f"Compte administrateur de la démo : {DEMO_ADMIN_EMAIL}")
    password = getpass.getpass("Mot de passe de ce compte (12 caractères minimum) : ")
    if password != getpass.getpass("Confirmer : "):
        print("Les deux saisies diffèrent.", file=sys.stderr)
        return 1
    market = load_market(settings.market)
    with _session(settings) as session:
        try:
            summary = seed_demo(
                session,
                market=market,
                storage=LocalFileStorage(settings.storage_dir),
                today=datetime.now(UTC).date(),
                now=datetime.now(UTC),
                admin_password=password,
            )
        except (DemoError, PasswordPolicyError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Démo prête : {summary.claims} dossiers ({summary.pending} en attente, "
        f"{summary.reviewed} traités), {summary.drafts} déclarations abandonnées, "
        f"{summary.policies} contrats."
    )
    return 0


Command = Callable[[argparse.Namespace, Settings], int]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claimpilot")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-user", help="créer un compte gestionnaire")
    p.add_argument("--email", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--admin", action="store_true", help="droits administrateur")
    p.set_defaults(func=cmd_create_user)

    p = sub.add_parser("reset-password", help="changer le mot de passe d'un compte")
    p.add_argument("--email", required=True)
    p.set_defaults(func=cmd_reset_password)

    p = sub.add_parser("import-policies", help="importer les contrats depuis un CSV")
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true", help="vérifier sans enregistrer")
    p.set_defaults(func=cmd_import_policies)

    p = sub.add_parser("send-reminders", help="relancer par SMS les déclarations inachevées")
    p.set_defaults(func=cmd_send_reminders)

    p = sub.add_parser("purge-expired", help="anonymiser les dossiers à conservation échue")
    p.set_defaults(func=cmd_purge_expired)

    p = sub.add_parser("seed-demo", help="remplir une base de démonstration vide")
    p.set_defaults(func=cmd_seed_demo)
    return parser


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    func: Command = args.func
    return func(args, settings or get_settings())


if __name__ == "__main__":
    raise SystemExit(main())
