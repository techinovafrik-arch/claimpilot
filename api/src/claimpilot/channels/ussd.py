"""Repli USSD : menu court pour les téléphones sans internet (*XXX#).

Une session USSD dure ~2-3 minutes et chaque écran fait au plus 182 caractères : on n'y
fait que l'essentiel (type de sinistre, blessés, véhicule roulant), puis la déclaration
continue par SMS, où le moteur FNOL saute les questions déjà répondues.

Format : celui des agrégateurs (texte cumulé des choix séparés par « * », réponse
préfixée par CON pour continuer ou END pour terminer). Un adaptateur par passerelle
traduit son format vers `UssdMenu.handle`.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from claimpilot.audit import append_event, mask_phone
from claimpilot.channels.base import InboundMessage
from claimpilot.channels.sms import SmsService
from claimpilot.core.extraction import loss_type_from_menu
from claimpilot.core.fnol import FnolEngine
from claimpilot.markets.base import MarketConfig, normalize_phone
from claimpilot.models import Channel, Claim, ClaimStatus, Conversation, LossType

USSD_MAX_CHARS = 182

MAIN = "ClaimPilot - Sinistre auto\n1 Déclarer un sinistre\n2 Suivre mon dossier"
LOSS_TYPE = (
    "Type de sinistre :\n1 Accident\n2 Vol\n3 Incendie\n4 Bris de glace\n"
    "5 Vandalisme\n6 Inondation/tempête\n7 Autre"
)
INJURIES = "Y a-t-il des blessés ?\n1 Oui\n2 Non"
DRIVABLE = "Le véhicule peut-il rouler ?\n1 Oui\n2 Non"
DONE = "Merci. Votre déclaration continue par SMS : répondez aux messages que vous allez recevoir."
DONE_INJURY = " En cas de blessé grave, appelez les secours."
INVALID = "Choix invalide. Recomposez le code pour recommencer."
BAD_PHONE = "Numéro non reconnu. Déclarez votre sinistre sur WhatsApp ou auprès de votre agence."
NO_CLAIM = "Aucun dossier trouvé pour ce numéro."
STATUS = "Dossier {number} : {status}."

# Ce que l'assuré voit de son dossier (jamais la catégorie de triage ni le score).
_PUBLIC_STATUS = {
    ClaimStatus.SUBMITTED: "reçu, en cours d'examen",
    ClaimStatus.TRIAGED: "en cours d'examen par un gestionnaire",
    ClaimStatus.ESCALATED: "en cours d'examen par un gestionnaire",
    ClaimStatus.CLOSED: "clôturé",
}

_YES_NO = {"1": True, "2": False}


@dataclass(frozen=True)
class UssdReply:
    text: str
    end: bool

    def render(self) -> str:
        return ("END " if self.end else "CON ") + self.text[: USSD_MAX_CHARS - 4]


class UssdMenu:
    def __init__(
        self, session: Session, engine: FnolEngine, sms: SmsService, market: MarketConfig
    ) -> None:
        self._s = session
        self._engine = engine
        self._sms = sms
        self._market = market

    def handle(self, session_id: str, phone_raw: str, text: str) -> UssdReply:
        phone = normalize_phone(self._market, phone_raw)
        if phone is None:
            return UssdReply(BAD_PHONE, end=True)
        steps = [s.strip() for s in text.split("*")] if text.strip() else []

        if not steps:
            return UssdReply(MAIN, end=False)
        if steps[0] == "2" and len(steps) == 1:
            return self._status(phone)
        if steps[0] != "1":
            return UssdReply(INVALID, end=True)

        answers = steps[1:]
        if not answers:
            return UssdReply(LOSS_TYPE, end=False)
        loss_type = loss_type_from_menu(answers[0])
        if loss_type is None:
            return UssdReply(INVALID, end=True)
        if len(answers) == 1:
            return UssdReply(INJURIES, end=False)
        if answers[1] not in _YES_NO:
            return UssdReply(INVALID, end=True)
        if len(answers) == 2:
            return UssdReply(DRIVABLE, end=False)
        if answers[2] not in _YES_NO or len(answers) > 3:
            return UssdReply(INVALID, end=True)

        injuries, drivable = _YES_NO[answers[1]], _YES_NO[answers[2]]
        if not self._already_started(session_id):
            self._start_sms_declaration(session_id, phone, loss_type, injuries, drivable)
        return UssdReply(DONE + (DONE_INJURY if injuries else ""), end=True)

    # --- étapes -------------------------------------------------------------------------

    def _already_started(self, session_id: str) -> bool:
        """La passerelle peut renvoyer le dernier écran : une session = une déclaration."""
        for conv in self._s.scalars(
            select(Conversation).where(Conversation.channel == Channel.SMS)
            .order_by(Conversation.created_at.desc()).limit(200)
        ):
            if conv.memory.get("ussd_session") == session_id:
                return True
        return False

    def _start_sms_declaration(
        self, session_id: str, phone: str, loss_type: LossType, injuries: bool, drivable: bool
    ) -> None:
        msg = InboundMessage(channel=Channel.SMS, sender_id=phone, sender_phone=phone)
        result = self._engine.start_prefilled(
            msg,
            source="ussd",
            loss_type=loss_type,
            has_injuries=injuries,
            vehicle_drivable=drivable,
        )
        conv = self._s.get(Conversation, result.conversation_id)
        assert conv is not None
        conv.memory["ussd_session"] = session_id
        append_event(
            self._s,
            actor="agent",
            action="ussd.declaration_started",
            entity_type="claim",
            entity_id=result.claim_id,
            payload={"from": mask_phone(phone)},
        )
        for reply in result.replies:
            self._sms.send(phone, reply, purpose="reply", claim_id=result.claim_id)

    def _status(self, phone: str) -> UssdReply:
        claim = self._s.scalars(
            select(Claim)
            .join(Conversation, Conversation.claim_id == Claim.id)
            .where(Conversation.user_phone == phone, Claim.claim_number.is_not(None))
            .order_by(Claim.submitted_at.desc())
            .limit(1)
        ).first()
        if claim is None or claim.claim_number is None:
            return UssdReply(NO_CLAIM, end=True)
        status = _PUBLIC_STATUS.get(claim.status, "en cours")
        return UssdReply(STATUS.format(number=claim.claim_number, status=status), end=True)
