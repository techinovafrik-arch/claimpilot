"""Types communs aux canaux : message entrant normalisé, médias, transcription."""

import enum
from dataclasses import dataclass, field
from typing import Protocol

from claimpilot.models import Channel


class MediaKind(enum.StrEnum):
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    DOCUMENT = "document"


@dataclass(frozen=True)
class InboundMedia:
    kind: MediaKind
    mime_type: str
    data: bytes
    caption: str | None = None


@dataclass(frozen=True)
class InboundMessage:
    """Message reçu d'un canal, déjà débarrassé du format propre au canal."""

    channel: Channel
    sender_id: str  # identifiant stable de l'expéditeur sur le canal (ex. wa_id)
    external_message_id: str | None = None
    text: str | None = None
    media: list[InboundMedia] = field(default_factory=list)
    sender_phone: str | None = None  # numéro brut, si le canal le fournit
    latitude: float | None = None
    longitude: float | None = None
    location_label: str | None = None


class Transcriber(Protocol):
    def transcribe(self, audio: bytes, mime_type: str, locale: str) -> str | None: ...


class NullTranscriber:
    """Aucune transcription (Phase 1) : l'agent demande d'écrire."""

    def transcribe(self, audio: bytes, mime_type: str, locale: str) -> str | None:
        return None
