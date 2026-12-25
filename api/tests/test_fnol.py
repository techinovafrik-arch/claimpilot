"""Parcours complets de déclaration (extracteur par règles, horloge fixe, aucun réseau)."""

import itertools
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from claimpilot.audit import verify_chain
from claimpilot.channels.base import InboundMedia, InboundMessage, MediaKind, NullTranscriber
from claimpilot.connectors.policy_source import MockPolicySource
from claimpilot.core import texts
from claimpilot.core.extraction import ExtractionContext, RuleBasedExtractor
from claimpilot.core.facts import ClaimFacts
from claimpilot.core.fnol import EngineResult, FnolEngine
from claimpilot.markets.base import load_market
from claimpilot.models import AttachmentKind, Channel, Claim, ClaimStatus, Message, MessageRole
from claimpilot.storage import LocalFileStorage

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)  # vendredi
MARKET = load_market("cima_ci")


class ScriptedExtractor(RuleBasedExtractor):
    """Règles + réponses imposées pour certains messages (simule un modèle)."""

    def __init__(self, scripted: dict[str, ClaimFacts] | None = None) -> None:
        self.scripted = scripted or {}

    def extract(self, text: str, ctx: ExtractionContext) -> ClaimFacts:
        return self.scripted.get(text) or super().extract(text, ctx)


class Chat:
    def __init__(
        self,
        session: Session,
        storage_dir: Path,
        extractor: RuleBasedExtractor,
        sender: str = "2250700000001",
        channel: Channel = Channel.WHATSAPP,
    ) -> None:
        self.session = session
        self.sender = sender
        self.channel = channel
        self.ids = itertools.count(1)
        self.engine = FnolEngine(
            session,
            market=MARKET,
            policy_source=MockPolicySource.from_market(MARKET),
            extractor=extractor,
            storage=LocalFileStorage(storage_dir),
            transcriber=NullTranscriber(),
            now=lambda: NOW,
        )
        self.last: EngineResult | None = None

    def send(self, text: str | None = None, **kw: Any) -> list[str]:
        message_id = kw.pop("message_id", f"wamid.{self.sender}.{next(self.ids)}")
        msg = InboundMessage(
            channel=self.channel,
            sender_id=self.sender,
            external_message_id=message_id,
            text=text,
            **kw,
        )
        self.last = self.engine.handle(msg)
        self.session.commit()
        return self.last.replies

    @property
    def claim(self) -> Claim:
        assert self.last and self.last.claim_id
        claim = self.session.get(Claim, self.last.claim_id)
        assert claim is not None
        return claim

    @property
    def state(self) -> str:
        assert self.last
        return self.last.state


PHOTO = InboundMedia(MediaKind.IMAGE, "image/jpeg", b"\xff\xd8fake-jpeg")


@pytest.fixture
def chat(session: Session, tmp_path: Path) -> Chat:
    return Chat(session, tmp_path / "storage", ScriptedExtractor())


def test_full_happy_path_whatsapp(chat: Chat, tmp_path: Path) -> None:
    replies = chat.send("Bonjour")
    assert replies[0] == MARKET.notice()
    assert "CI-AUTO-0001" in replies[1] and "1234AB01" in replies[1]
    assert chat.state == "confirm_policy"

    assert chat.send("oui") == [texts.ASK_DESCRIPTION]
    assert chat.claim.policy_number == "CI-AUTO-0001"

    replies = chat.send(
        "Un taxi m'a percuté par l'arrière au feu rouge hier vers 18h30, pare-choc enfoncé"
    )
    assert replies == [texts.QUESTIONS["location_text"]]  # date et heure déjà comprises
    assert chat.claim.description and "taxi" in chat.claim.description

    assert chat.send("Cocody, boulevard Latrille") == [texts.QUESTIONS["has_injuries"]]
    assert chat.send("non") == [texts.QUESTIONS["third_party_involved"]]
    assert chat.send("oui") == [texts.QUESTIONS["third_party_plate"]]
    assert chat.send("5678 CD 01") == [texts.QUESTIONS["police_report"]]
    assert chat.send("non") == [texts.QUESTIONS["vehicle_drivable"]]
    assert chat.send("oui") == [texts.ASK_PHOTOS]
    assert chat.state == "attachments"

    assert chat.send(media=[PHOTO]) == [texts.PHOTO_RECEIVED.format(count=1)]

    summary, confirm = chat.send("terminé")
    assert confirm == texts.CONFIRM_SUMMARY
    assert "24/12/2026 vers 18:30" in summary
    assert "Cocody, boulevard Latrille" in summary
    assert "5678CD01" in summary
    assert "Blessés : non" in summary

    replies = chat.send("oui")
    assert replies == [texts.SUBMITTED.format(number="CI-2026-000001"), texts.CSAT_QUESTION]
    claim = chat.claim
    assert claim.status == ClaimStatus.SUBMITTED
    assert claim.claim_number == "CI-2026-000001"
    assert claim.flags == []
    assert claim.has_injuries is False and claim.third_party_involved is True
    assert claim.vehicle_drivable is True and claim.police_report_available is False
    assert len(claim.attachments) == 1
    assert claim.attachments[0].kind == AttachmentKind.PHOTO
    stored = tmp_path / "storage" / claim.attachments[0].storage_key
    assert stored.read_bytes() == PHOTO.data

    assert chat.send("merci") == [texts.ALREADY_SUBMITTED.format(number="CI-2026-000001")]
    assert verify_chain(chat.session).valid


def test_injury_sends_emergency_numbers_and_escalates(chat: Chat) -> None:
    chat.send("Bonjour")
    chat.send("oui")
    replies = chat.send("Une moto m'a heurté hier à 9h, mon passager est blessé")
    assert replies[0] == MARKET.emergency()
    assert "185" in replies[0]
    assert replies[1] == texts.QUESTIONS["location_text"]
    for answer in ["Yopougon", "non", "oui", "non"]:
        replies = chat.send(answer)
    assert replies == [texts.ASK_PHOTOS]  # numéros d'urgence envoyés une seule fois
    chat.send("terminé")
    replies = chat.send("oui")
    assert replies[-1] == texts.SUBMITTED_PRIORITY
    assert chat.claim.status == ClaimStatus.ESCALATED
    assert "injury" in chat.claim.flags


def test_handoff_at_any_time(chat: Chat) -> None:
    chat.send("Bonjour")
    assert chat.send("Je veux parler à un conseiller svp") == [texts.HANDOFF]
    assert chat.state == "handoff"
    assert chat.claim.status == ClaimStatus.ESCALATED
    assert "handoff_requested" in chat.claim.flags
    assert chat.send("allô ?") == [texts.HANDOFF_WAIT]


def test_identification_by_plate_when_phone_unknown(session: Session, tmp_path: Path) -> None:
    chat = Chat(session, tmp_path, ScriptedExtractor(), sender="dev:abc", channel=Channel.WEB)
    replies = chat.send("Bonjour")
    assert replies[1] == texts.ASK_IDENTIFICATION
    assert chat.send("inconnu") == [texts.POLICY_NOT_FOUND]
    replies = chat.send("1234 AB 01")
    assert "CI-AUTO-0001" in replies[0]
    assert chat.send("non") == [texts.ASK_IDENTIFICATION]


def test_identification_gives_up_after_three_attempts(session: Session, tmp_path: Path) -> None:
    chat = Chat(session, tmp_path, ScriptedExtractor(), sender="dev:x", channel=Channel.WEB)
    chat.send("Bonjour")
    chat.send("abc")
    chat.send("def")
    replies = chat.send("ghi")
    assert replies == [texts.POLICY_GIVE_UP, texts.ASK_DESCRIPTION]
    assert "policy_not_identified" in chat.claim.flags
    assert chat.claim.policy_number is None


def test_duplicate_message_is_ignored(chat: Chat) -> None:
    chat.send("Bonjour", message_id="wamid.same")
    assert chat.send("Bonjour", message_id="wamid.same") == []
    user_messages = chat.session.scalars(
        select(Message).where(Message.role == MessageRole.USER)
    ).all()
    assert len(user_messages) == 1


def test_voice_note_asks_to_write(chat: Chat) -> None:
    chat.send("Bonjour")
    voice = InboundMedia(MediaKind.AUDIO, "audio/ogg; codecs=opus", b"OggS")
    assert chat.send(media=[voice]) == [texts.VOICE_UNSUPPORTED]
    assert chat.state == "confirm_policy"


def test_shared_location_answers_location_question(chat: Chat) -> None:
    chat.send("Bonjour")
    chat.send("oui")
    chat.send("Accrochage hier à 8h dans un embouteillage")
    replies = chat.send(latitude=5.3599, longitude=-4.0083, location_label="Plateau, Abidjan")
    assert replies == [texts.QUESTIONS["has_injuries"]]
    assert chat.claim.location_text == "Plateau, Abidjan"
    assert chat.claim.latitude == pytest.approx(5.3599)


def test_future_date_is_rejected(chat: Chat) -> None:
    chat.send("Bonjour")
    chat.send("oui")
    chat.send("Rayure sur la portière, sur un parking")
    assert chat.send("le 30/12/2026") == [texts.FUTURE_DATE + texts.QUESTIONS["occurred_date"]]


def test_unclear_answer_is_skipped_after_retries(chat: Chat) -> None:
    chat.send("Bonjour")
    chat.send("oui")
    chat.send("Rétroviseur cassé hier à 7h")
    chat.send("Marcory zone 4")
    assert chat.send("euh") == [texts.NOT_UNDERSTOOD + texts.QUESTIONS["has_injuries"]]
    replies = chat.send("je sais pas")
    assert replies[0] == texts.SKIP_FIELD
    assert replies[1] == texts.QUESTIONS["third_party_involved"]


def test_late_declaration_and_policy_not_in_force_flags(
    session: Session, tmp_path: Path
) -> None:
    # CI-AUTO-0002 est expirée.
    chat = Chat(session, tmp_path, ScriptedExtractor(), sender="2250500000002")
    chat.send("Bonjour")
    chat.send("oui")
    chat.send("Choc contre un poteau le 01/12/2026 à 22h")
    for answer in ["Bouaké", "non", "non", "non", "oui", "pas de photo"]:
        chat.send(answer)
    chat.send("oui")
    assert "possibly_late_declaration" in chat.claim.flags
    assert "policy_not_in_force_on_loss_date" in chat.claim.flags


def test_summary_correction(session: Session, tmp_path: Path) -> None:
    extractor = ScriptedExtractor(
        {"le lieu c'est Yopougon": ClaimFacts(location_text="Yopougon, carrefour Siporex")}
    )
    chat = Chat(session, tmp_path, extractor)
    chat.send("Bonjour")
    chat.send("oui")
    chat.send("Accrochage hier à 8h")
    for answer in ["Adjamé", "non", "non", "non", "oui", "terminé"]:
        chat.send(answer)
    replies = chat.send("le lieu c'est Yopougon")
    assert replies[0] == texts.CORRECTION_NOTED
    assert "Yopougon, carrefour Siporex" in replies[1]
    assert chat.send("blabla") == [texts.SUMMARY_NOT_UNDERSTOOD]
    chat.send("oui")
    assert chat.claim.status == ClaimStatus.SUBMITTED


def test_new_claim_after_submission(chat: Chat) -> None:
    chat.send("Bonjour")
    chat.send("oui")
    chat.send("Accrochage hier à 8h")
    for answer in ["Adjamé", "non", "non", "non", "oui", "terminé", "oui"]:
        chat.send(answer)
    first = chat.claim.id
    replies = chat.send("nouvelle déclaration")
    assert replies[0] == MARKET.notice()
    assert chat.claim.id != first


def test_certificate_photo_with_model(session: Session, tmp_path: Path) -> None:
    class Reader(ScriptedExtractor):
        def read_certificate(self, image: bytes, mime_type: str) -> ClaimFacts:
            return ClaimFacts(policy_number="CI-AUTO-0003")

    chat = Chat(session, tmp_path, Reader(), sender="dev:y", channel=Channel.WEB)
    chat.send("Bonjour")
    replies = chat.send(media=[PHOTO])
    assert "CI-AUTO-0003" in replies[0]
    assert chat.claim.attachments[0].kind == AttachmentKind.INSURANCE_CERTIFICATE
