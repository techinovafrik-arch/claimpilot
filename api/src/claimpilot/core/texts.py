"""Textes de l'agent (français). Courts : ils sont lus sur WhatsApp."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from claimpilot.models import Claim

QUESTIONS: dict[str, str] = {
    "occurred_date": (
        "Quand l'accident a-t-il eu lieu ? Donnez la date et l'heure approximative "
        "(ex. « hier vers 18h »)."
    ),
    "location_text": (
        "Où l'accident s'est-il produit ? Ville, quartier, rue ou repère. "
        "Vous pouvez aussi partager votre position WhatsApp."
    ),
    "has_injuries": (
        "Y a-t-il des blessés (vous, vos passagers ou d'autres personnes) ? Répondez oui ou non."
    ),
    "third_party_involved": (
        "Un autre véhicule ou une autre personne est-il impliqué ? Répondez oui ou non."
    ),
    "third_party_plate": (
        "Connaissez-vous l'immatriculation de l'autre véhicule ? Envoyez-la, ou répondez « non »."
    ),
    "police_report": (
        "Un constat amiable ou un procès-verbal (police / gendarmerie) a-t-il été établi ? "
        "Répondez oui ou non."
    ),
    "vehicle_drivable": "Votre véhicule peut-il encore rouler ? Répondez oui ou non.",
    "loss_type": (
        "De quel type de sinistre s'agit-il ? Répondez par un chiffre :\n"
        "1 Accident / collision\n2 Vol\n3 Incendie\n4 Bris de glace (pare-brise, vitres)\n"
        "5 Vandalisme\n6 Inondation, chute d'arbre, tempête\n7 Autre"
    ),
}

LOSS_TYPE_LABELS: dict[str, str] = {
    "collision": "Accident / collision",
    "theft": "Vol",
    "fire": "Incendie",
    "glass": "Bris de glace",
    "vandalism": "Vandalisme",
    "natural": "Événement naturel",
    "other": "Autre",
}

# Questions qui ne correspondent pas à un champ du sinistre (contexte pour l'extraction).
CONTEXT_QUESTIONS: dict[str, str] = {
    "identify": "Numéro de police, immatriculation ou photo de l'attestation d'assurance ?",
    "confirm_policy": "Est-ce bien le véhicule concerné ? (oui / non)",
    "description": "Racontez ce qui s'est passé.",
    "attachments": "Envoyez des photos des dégâts, puis écrivez « terminé ».",
    "confirm_summary": (
        "Tout est correct ? Répondez « oui » pour envoyer, ou indiquez la correction."
    ),
}

ASK_IDENTIFICATION = (
    "Pour retrouver votre contrat, envoyez le numéro de police, l'immatriculation du véhicule, "
    "ou une photo de votre attestation d'assurance."
)
POLICY_NOT_FOUND = (
    "Je n'ai pas trouvé de contrat correspondant. Vérifiez le numéro ou l'immatriculation, "
    "ou envoyez une photo de votre attestation d'assurance."
)
POLICY_GIVE_UP = (
    "Je n'arrive pas à retrouver votre contrat, ce n'est pas bloquant : un gestionnaire le "
    "retrouvera. Continuons la déclaration."
)
MULTIPLE_POLICIES = (
    "Plusieurs contrats sont liés à ce numéro ({plates}). "
    "Envoyez l'immatriculation du véhicule concerné."
)
CONFIRM_POLICY = (
    "J'ai trouvé votre contrat {policy} pour le véhicule {plate}. "
    "Est-ce bien le véhicule concerné ? Répondez oui ou non."
)
ASK_DESCRIPTION = (
    "Merci. Racontez-moi ce qui s'est passé, avec vos mots : comment l'accident est arrivé, "
    "et ce qui est endommagé."
)
NOT_UNDERSTOOD = "Je n'ai pas bien compris. "
SKIP_FIELD = "Pas de souci, on continue."
FUTURE_DATE = "Cette date semble être dans le futur. "
ASK_PHOTOS = (
    "Envoyez maintenant des photos des dégâts, et du constat ou du PV si vous en avez. "
    "Écrivez « terminé » quand c'est fini (ou « pas de photo »)."
)
PHOTO_RECEIVED = "Pièce reçue ({count} au total). Envoyez-en d'autres ou écrivez « terminé »."
PHOTOS_REMINDER = "C'est noté. Envoyez vos photos, ou écrivez « terminé » pour continuer."
CONFIRM_SUMMARY = (
    "Tout est correct ? Répondez « oui » pour envoyer la déclaration, "
    "ou écrivez ce qu'il faut corriger."
)
SUMMARY_NOT_UNDERSTOOD = (
    "Je n'ai pas compris la correction. Répondez « oui » pour envoyer, ou précisez "
    "(ex. « le lieu est Cocody, boulevard Latrille »)."
)
CORRECTION_NOTED = "C'est corrigé."
SUBMITTED = (
    "Votre déclaration est enregistrée sous le numéro {number}. "
    "Un gestionnaire va l'étudier et vous recontactera sur ce numéro. "
    "Conservez vos photos et documents."
)
SUBMITTED_PRIORITY = "Comme il y a des blessés, un conseiller vous contactera en priorité."
ALREADY_SUBMITTED = (
    "Votre déclaration {number} est déjà enregistrée. Pour une nouvelle déclaration, écrivez "
    "« nouvelle déclaration ». Pour parler à un conseiller, écrivez « conseiller »."
)
ATTACHMENT_ADDED = "Pièce ajoutée à votre dossier {number}."
CSAT_QUESTION = (
    "Une dernière question : comment s'est passée cette déclaration ? "
    "Répondez par un chiffre de 1 (mauvais) à 5 (excellent)."
)
CSAT_THANKS = "Merci pour votre avis, il nous aide à améliorer ce service."
HANDOFF = (
    "Je transmets votre dossier à un conseiller humain, qui vous recontactera sur ce numéro. "
    "Tout ce que vous m'avez déjà indiqué est conservé."
)
HANDOFF_WAIT = "Un conseiller va vous répondre. Vous pouvez envoyer des photos en attendant."
VOICE_UNSUPPORTED = (
    "Je ne peux pas encore écouter les notes vocales. Pouvez-vous écrire votre réponse ?"
)

DONE_WORDS = {
    "terminé", "termine", "terminer", "fini", "fin", "c'est tout", "cest tout",
    "pas de photo", "pas de photos", "aucune", "aucune photo", "rien", "non", "ok",
}
NEW_CLAIM_WORDS = ("nouvelle déclaration", "nouvelle declaration", "nouveau sinistre")


def _yes_no(value: bool | None) -> str:
    return "—" if value is None else ("oui" if value else "non")


def to_local(dt: datetime, tz: str) -> datetime:
    """Convertit vers le fuseau du marché (une date naïve venant de la base est en UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(tz))


def render_summary(
    claim: Claim, third_party_plate: str | None, attachments: int, tz: str
) -> str:
    if claim.occurred_at is None:
        when = "—"
    elif "time_unknown" in claim.flags:
        when = to_local(claim.occurred_at, tz).strftime("%d/%m/%Y")
    else:
        when = to_local(claim.occurred_at, tz).strftime("%d/%m/%Y vers %H:%M")
    third = _yes_no(claim.third_party_involved)
    if claim.third_party_involved:
        third += f" (immatriculation : {third_party_plate or 'inconnue'})"
    lines = [
        "Récapitulatif de votre déclaration :",
        f"• Contrat : {claim.policy_number or 'à retrouver par le gestionnaire'}",
        f"• Type : {LOSS_TYPE_LABELS.get(claim.loss_type or '', '—')}",
        f"• Date : {when}",
        f"• Lieu : {claim.location_text or '—'}",
        f"• Circonstances : {claim.description or '—'}",
        f"• Blessés : {_yes_no(claim.has_injuries)}",
        f"• Autre partie impliquée : {third}",
        f"• Constat / PV : {_yes_no(claim.police_report_available)}",
        f"• Véhicule roulant : {_yes_no(claim.vehicle_drivable)}",
        f"• Pièces jointes : {attachments}",
    ]
    return "\n".join(lines)
