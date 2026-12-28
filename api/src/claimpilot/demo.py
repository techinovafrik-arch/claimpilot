"""Base de démonstration pour un rendez-vous assureur.

Remplit une base VIDE avec trois semaines d'activité fictive, en passant par le vrai
parcours (conversation WhatsApp, triage, accusés SMS, revue des gestionnaires) :
indicateurs, file, journal d'audit et SMS sont donc cohérents entre eux.

- Toutes les personnes, numéros et plaques sont fictifs.
- La lecture des photos est simulée (aucun appel à un service payant).
- Les dates sont recalées sur le jour de préparation : à relancer le matin de la démo.
- Les contrats de démo n° CI-AUTO-0001 à 0005 sont recopiés en base avec des dates
  valides, pour la déclaration faite en direct pendant le rendez-vous.

    uv run python -m claimpilot.cli seed-demo
    (avec CLAIMPILOT_DATABASE_URL sur demo.db et CLAIMPILOT_STORAGE_DIR sur storage-demo ;
    scripts/demo.ps1 règle les deux)
"""

import hashlib
import json
import random
import secrets
import struct
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claimpilot.auth import create_user
from claimpilot.channels.base import InboundMessage, NullTranscriber
from claimpilot.channels.sms import SimulatorGateway, SmsService
from claimpilot.connectors.policy_import import store_policies
from claimpilot.connectors.policy_source import MockPolicySource, PolicyRecord
from claimpilot.core.extraction import RuleBasedExtractor
from claimpilot.core.fnol import FnolEngine
from claimpilot.core.pilot import fast_track_enabled, set_fast_track
from claimpilot.core.review import ReviewAction, latest_decision, review
from claimpilot.core.triage import TriageService
from claimpilot.core.vision import DamageAssessment, NullVision
from claimpilot.eval.run import ScenarioVision, eval_policies, run_scenario
from claimpilot.eval.scenarios import TODAY, Scenario, generate
from claimpilot.markets.base import MarketConfig
from claimpilot.models import (
    Channel,
    Claim,
    Conversation,
    SmsMessage,
    TriageCategory,
    User,
    UserRole,
)
from claimpilot.storage import Storage

HANDLERS = ("Awa Koné", "Yao Kouassi", "Fatou Diabaté")  # gestionnaires fictifs
DEMO_ADMIN_EMAIL = "demo@claimpilot.local"
HOLDERS = [
    "Kouadio Aya",
    "Bamba Souleymane",
    "N'Guessan Marie-Laure",
    "Traoré Ibrahim",
    "Koffi Ange",
    "Ouattara Mariam",
    "Diallo Moussa",
    "Yapi Christelle",
    "Coulibaly Drissa",
    "Konan Estelle",
    "Touré Aminata",
    "Gbagbo Serge",
    "Kra Pélagie",
    "Soro Adama",
    "Assi Bérénice",
]
CSAT = [5, 5, 4, 5, 4, 3, 5, 4, 2, 5]


class DemoError(RuntimeError):
    pass


@dataclass(frozen=True)
class DemoSummary:
    claims: int
    drafts: int
    reviewed: int
    pending: int
    policies: int


DEMO_VISION = "démo (lecture des photos simulée)"


def _damage_key(photos: Sequence[tuple[bytes, str]], description: str | None) -> str:
    """Clé de stockage d'une lecture simulée. Le récit compte : une photo réutilisée dans
    deux dossiers n'y est pas lue de la même façon."""
    digest = hashlib.sha256((description or "").encode())
    for photo in sorted(hashlib.sha256(data).digest() for data, _ in photos):
        digest.update(photo)
    return f"demo-readings/{digest.hexdigest()}.json"


class _DemoVision(ScenarioVision):
    """Lit les photos selon le scénario et garde la lecture pour `StoredDemoVision`."""

    model_version = DEMO_VISION

    def __init__(self, storage: Storage) -> None:
        super().__init__()
        self._storage = storage

    def assess_damage(
        self, photos: Sequence[tuple[bytes, str]], description: str | None, market_hint: str
    ) -> DamageAssessment | None:
        damage = super().assess_damage(photos, description, market_hint)
        if damage is not None:
            self._storage.put(
                _damage_key(photos, description), damage.model_dump_json().encode()
            )
        return damage


class StoredDemoVision(NullVision):
    """Vision de l'API de démo : retrouve les lectures simulées à la préparation, pour que
    « Relancer le triage » redonne le même résultat. Toute autre photo reste non analysée."""

    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    @property
    def model_version(self) -> str | None:
        return DEMO_VISION

    def assess_damage(
        self, photos: list[tuple[bytes, str]], description: str | None, market_hint: str
    ) -> DamageAssessment | None:
        try:
            raw = self._storage.get(_damage_key(photos, description))
        except FileNotFoundError:
            return None
        return DamageAssessment.model_validate(json.loads(raw))


class _Clock:
    """Heure simulée qui avance un peu à chaque lecture (durées de déclaration réalistes)."""

    def __init__(self, start: datetime, step: timedelta) -> None:
        self.current = start
        self._step = step

    def __call__(self) -> datetime:
        value = self.current
        self.current += self._step
        return value


def placeholder_photo(seed: str) -> bytes:
    """PNG 160×100 unique par graine : un fond de carrosserie et une zone abîmée."""
    rng = random.Random(seed)  # noqa: S311 - image décorative
    w, h = 160, 100
    base = [rng.randint(60, 200) for _ in range(3)]
    cx, cy, r = rng.randint(40, 120), rng.randint(30, 70), rng.randint(14, 26)
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            shade = 1.0 - 0.35 * y / h
            if (x - cx) ** 2 + (y - cy) ** 2 < r * r:
                row += bytes([40, 40, 45])
            else:
                row += bytes(min(255, int(c * shade)) for c in base)
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


def _shift(s: Scenario, delta: timedelta) -> Scenario:
    """Recale un scénario du banc (écrit pour le 21/12/2026) sur un autre jour."""
    photos = {p: placeholder_photo(p.decode(errors="replace")) for p in s.photos}
    return replace(
        s,
        occurred=s.occurred + delta,
        photos=[photos[p] for p in s.photos],
        report=(
            s.report.model_copy(update={"accident_date": s.report.accident_date + delta})
            if s.report and s.report.accident_date
            else s.report
        ),
    )


def _shift_policy(p: PolicyRecord, delta: timedelta, *, keep_active: bool) -> PolicyRecord:
    start = p.start_date + delta
    end = p.end_date + delta
    if keep_active and p.status == "active":
        end = max(end, start + timedelta(days=364))
    return p.model_copy(update={"start_date": start, "end_date": end})


def _at(day: date, minutes: int) -> datetime:
    return datetime.combine(day, time(8, 0), tzinfo=UTC) + timedelta(minutes=minutes)


def seed_demo(
    session: Session,
    *,
    market: MarketConfig,
    storage: Storage,
    today: date,
    now: datetime | None = None,
    admin_password: str | None = None,
    n: int = 32,
    seed: int = 11,
) -> DemoSummary:
    """`now` : heure de préparation ; les dossiers du jour sont datés avant elle."""
    now = now or datetime.combine(today, time(20, 0), tzinfo=UTC)
    if session.scalar(select(func.count()).select_from(Claim)):
        raise DemoError("La base contient déjà des dossiers : préparer la démo sur une base vide.")
    if session.scalar(select(func.count()).select_from(User)):
        raise DemoError("La base contient déjà des comptes : préparer la démo sur une base vide.")
    rng = random.Random(seed)  # noqa: S311 - données de démonstration reproductibles

    # Comptes : l'administrateur de démo (mot de passe choisi par la personne qui présente)
    # et les gestionnaires fictifs, dont le mot de passe aléatoire n'est connu de personne.
    if admin_password is not None:
        create_user(
            session,
            email=DEMO_ADMIN_EMAIL,
            full_name="Compte de démonstration",
            password=admin_password,
            role=UserRole.ADMIN,
            created_by="demo",
        )
    for k, name in enumerate(HANDLERS):
        create_user(
            session,
            email=f"gestionnaire{k + 1}@claimpilot.local",
            full_name=name,
            password=secrets.token_urlsafe(24),
            role=UserRole.ADMIN if k == 0 else UserRole.HANDLER,
            created_by="demo",
        )

    # Contrats utilisés en direct (numéros 0700000001, etc.), valides au jour de la démo.
    live = [
        _shift_policy(p, today - TODAY, keep_active=True)
        for p in MockPolicySource.from_market(market).records
    ]

    scenarios = generate(n, seed)
    days_ago = sorted((rng.randint(1, 21) for _ in scenarios), reverse=True)
    days_ago[-4:] = [0, 0, 0, 1]  # quelques dossiers frais dans la file
    copies = eval_policies(market, scenarios)
    plan: list[tuple[Scenario, PolicyRecord, date, int]] = []
    for i, (s, ago) in enumerate(zip(scenarios, days_ago, strict=True)):
        day = today - timedelta(days=ago)
        delta = day - TODAY
        policy = _shift_policy(copies[s.id], delta, keep_active=False).model_copy(
            update={
                "holder_name": HOLDERS[i % len(HOLDERS)],
                "policy_number": f"CI-AUTO-{1001 + i}",
                # Plaque propre à chaque contrat : l'identification par plaque reste univoque.
                "vehicle_plate": f"{2001 + i}DM01",
            }
        )
        shifted = _shift(s, delta)
        if shifted.report:
            # Le constat cite la plaque de l'assuré : suivre la nouvelle.
            old = copies[s.id].vehicle_plate
            plates = [policy.vehicle_plate if p == old else p for p in shifted.report.plates]
            shifted.report = shifted.report.model_copy(update={"plates": plates})
        plan.append((shifted, policy, day, ago))
    policies = live + [p for _, p, _, _ in plan]
    store_policies(session, policies, market, actor="demo")
    source = MockPolicySource(market, policies)
    vision = _DemoVision(storage)

    # Interrupteur du pilote allumé il y a dix jours (les dossiers d'avant n'en profitent pas).
    switch_day = today - timedelta(days=10)
    reviewed = pending = 0
    for i, (s, policy, day, ago) in enumerate(plan):
        begin = (
            now - timedelta(minutes=rng.randint(40, 300))
            if ago == 0
            else _at(day, rng.randint(0, 11 * 60))
        )
        clock = _Clock(begin, timedelta(seconds=rng.randint(25, 45)))
        start = clock.current
        if day >= switch_day and not fast_track_enabled(session):
            set_fast_track(
                session, True, actor=HANDLERS[0], now=clock(), reason="lancement du pilote"
            )
        engine = _engine(session, market, source, vision, storage, clock)
        vision.current = s
        sender = policy.holder_phone.lstrip("+")
        claim, _, note = run_scenario(engine, session, s, sender, opening="Bonjour")
        if claim is None:
            raise DemoError(f"Scénario {s.id} non abouti : {note}")
        if not claim.has_injuries and rng.random() < 0.75:
            engine.handle(
                InboundMessage(
                    channel=Channel.WHATSAPP,
                    sender_id=sender,
                    external_message_id=f"wamid.{s.id}.csat",
                    text=str(rng.choice(CSAT)),
                )
            )
        session.flush()
        _backdate(session, _conversation_of(session, policy.holder_phone), start, clock.current)
        if ago <= 1:
            pending += 1
        else:
            _review(session, claim, clock, rng, i, ago, market)
            reviewed += 1
        session.commit()

    # Assurés à part pour les déclarations abandonnées (ni ceux du direct, ni ceux déjà servis).
    template = copies[scenarios[0].id]
    draft_policies = [
        _shift_policy(template, today - TODAY, keep_active=True).model_copy(
            update={
                "policy_number": f"CI-AUTO-{1901 + k}",
                "holder_phone": f"+22507990000{k:02d}",
                "holder_name": name,
                "vehicle_plate": f"{2901 + k}DM01",
            }
        )
        for k, name in enumerate(["Aka Jean-Marc", "Doumbia Kadi", "Brou Fernand"])
    ]
    store_policies(session, draft_policies, market, actor="demo")
    source = MockPolicySource(market, policies + draft_policies)
    drafts = _abandoned(session, market, source, vision, storage, today, rng, draft_policies)
    session.commit()
    return DemoSummary(
        claims=len(plan),
        drafts=drafts,
        reviewed=reviewed,
        pending=pending,
        policies=len(policies) + len(draft_policies),
    )


def _backdate(session: Session, conv: Conversation, start: datetime, end: datetime) -> None:
    """Date la conversation et ses traces à l'heure simulée (sinon : heure de préparation).

    Le journal d'audit, lui, garde l'heure réelle de préparation : le modifier casserait
    sa chaîne de hachage."""
    msgs = list(conv.messages)
    step = (end - start) / max(len(msgs) - 1, 1)
    for j, m in enumerate(msgs):
        m.created_at = start + step * j
    conv.created_at, conv.updated_at = start, end
    claim = session.get(Claim, conv.claim_id) if conv.claim_id else None
    if claim is None:
        return
    claim.created_at = start
    claim.updated_at = end
    submitted = claim.submitted_at or end
    for a in claim.attachments:
        a.created_at = start + (submitted - start) * 0.6
    for d in claim.triage_decisions:
        d.created_at = submitted
    for sms in session.scalars(select(SmsMessage).where(SmsMessage.claim_id == claim.id)):
        sms.created_at = submitted


def _conversation_of(session: Session, phone: str) -> Conversation:
    conv = session.scalars(
        select(Conversation)
        .where(Conversation.user_phone == phone)
        .order_by(Conversation.created_at.desc())
    ).first()
    assert conv is not None, phone
    return conv


def _engine(
    session: Session,
    market: MarketConfig,
    source: MockPolicySource,
    vision: _DemoVision,
    storage: Storage,
    clock: Callable[[], datetime],
) -> FnolEngine:
    triage = TriageService(
        session, market=market, policy_source=source, vision=vision, storage=storage, now=clock
    )
    sms = SmsService(
        session, SimulatorGateway(), sender_id="ClaimPilot", timezone=market.timezone, now=clock
    )
    return FnolEngine(
        session,
        market=market,
        policy_source=source,
        extractor=RuleBasedExtractor(),
        storage=storage,
        transcriber=NullTranscriber(),
        now=clock,
        triage=triage,
        on_submitted=sms.acknowledge,
        fast_track=lambda: fast_track_enabled(session),
    )


def _review(
    session: Session,
    claim: Claim,
    clock: _Clock,
    rng: random.Random,
    i: int,
    ago: int,
    market: MarketConfig,
) -> None:
    """Ce qu'auraient fait les gestionnaires, avec un délai de revue réaliste."""
    decision = latest_decision(claim)
    assert decision is not None
    handler = HANDLERS[i % len(HANDLERS)]
    clock.current += timedelta(minutes=rng.randint(25, 5 * 60))
    sms = SmsService(
        session, SimulatorGateway(), sender_id="ClaimPilot", timezone=market.timezone, now=clock
    )
    coverage = (decision.coverage or {}).get("status")
    category = decision.category

    def act(
        action: ReviewAction, *, note: str | None = None, to: TriageCategory | None = None
    ) -> None:
        when = clock()
        done = review(
            session, claim, handler=handler, action=action, now=when, category=to, note=note
        )
        session.flush()
        done.created_at = when

    def notify(purpose: str) -> None:
        sent = sms.notify_status(claim, purpose)
        if sent is not None:
            sent.created_at = clock.current

    if coverage == "not_covered":
        act(
            ReviewAction.CLOSE,
            note="Garantie non souscrite ou contrat expiré : assuré informé par téléphone.",
        )
        notify("status_closed")
        return
    if category == TriageCategory.POTENTIAL_FRAUD and i % 2 == 0:
        act(
            ReviewAction.RECLASSIFY,
            to=TriageCategory.COMPLEX,
            note="Véhicule vu en agence : dégâts récents, pas d'indice de fraude.",
        )
    else:
        act(ReviewAction.APPROVE)
        if category == TriageCategory.POTENTIAL_FRAUD:
            return  # reste chez l'enquêteur
    notify("status_approved")
    first_review = claim.reviewed_at
    if ago >= 9 and category in (TriageCategory.SIMPLE, TriageCategory.COMPLEX):
        clock.current += timedelta(days=rng.randint(3, 7))
        act(ReviewAction.CLOSE, note="Réparation effectuée, facture du garage reçue et réglée.")
        notify("status_closed")
        # L'indicateur « délai de revue » mesure la prise en charge, pas la clôture.
        claim.reviewed_at = first_review


def _abandoned(
    session: Session,
    market: MarketConfig,
    source: MockPolicySource,
    vision: _DemoVision,
    storage: Storage,
    today: date,
    rng: random.Random,
    policies: list[PolicyRecord],
) -> int:
    """Quelques déclarations commencées puis abandonnées (indicateur « abandons »)."""
    starts = [
        ("Bonjour", "J'ai eu un petit accrochage au rond-point d'Angré"),
        ("Bonsoir", "On m'a cassé le rétroviseur pendant la nuit"),
        ("Bonjour", None),
    ]
    for k, (hello, text) in enumerate(starts):
        start = _at(today - timedelta(days=2 + 3 * k), rng.randint(0, 600))
        clock = _Clock(start, timedelta(seconds=20))
        engine = _engine(session, market, source, vision, storage, clock)
        sender = policies[k].holder_phone.lstrip("+")
        for j, body in enumerate(t for t in (hello, text) if t):
            engine.handle(
                InboundMessage(
                    channel=Channel.WHATSAPP,
                    sender_id=sender,
                    external_message_id=f"wamid.draft{k}.{j}",
                    text=body,
                )
            )
        session.flush()
        conv = _conversation_of(session, policies[k].holder_phone)
        _backdate(session, conv, start, clock.current)
    return len(starts)
