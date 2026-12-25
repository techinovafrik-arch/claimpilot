"""Canal WhatsApp — API Cloud de Meta (WhatsApp Business Platform).

- Webhook entrant : vérification de signature (X-Hub-Signature-256, HMAC-SHA256 du corps brut
  avec l'app secret), puis extraction des messages utiles (texte, image, vocal, document,
  position, réponses de boutons). Les accusés de lecture / statuts sont ignorés.
- Sortant : envoi de texte et téléchargement des médias via la Graph API.
"""

import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from claimpilot.channels.base import InboundMedia, InboundMessage, MediaKind
from claimpilot.models import Channel

logger = logging.getLogger("claimpilot.whatsapp")

MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 4096
_MEDIA_TYPES = {
    "image": MediaKind.IMAGE,
    "audio": MediaKind.AUDIO,
    "video": MediaKind.VIDEO,
    "document": MediaKind.DOCUMENT,
}


def verify_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


@dataclass(frozen=True)
class MediaRef:
    kind: MediaKind
    media_id: str
    mime_type: str
    caption: str | None = None


@dataclass(frozen=True)
class WhatsAppInbound:
    sender_id: str  # wa_id = numéro international sans « + »
    message_id: str  # wamid, unique : sert à ignorer les renvois
    text: str | None = None
    media: list[MediaRef] = field(default_factory=list)
    latitude: float | None = None
    longitude: float | None = None
    location_label: str | None = None


def parse_webhook(payload: dict[str, Any]) -> list[WhatsAppInbound]:
    out: list[WhatsAppInbound] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            for m in (change.get("value") or {}).get("messages") or []:
                parsed = _parse_message(m)
                if parsed is not None:
                    out.append(parsed)
    return out


def _parse_message(m: dict[str, Any]) -> WhatsAppInbound | None:
    sender, message_id, kind = m.get("from"), m.get("id"), m.get("type")
    if not isinstance(sender, str) or not isinstance(message_id, str):
        return None
    if kind == "text":
        return WhatsAppInbound(sender, message_id, text=(m.get("text") or {}).get("body"))
    if kind in _MEDIA_TYPES:
        obj = m.get(kind) or {}
        if not obj.get("id"):
            return None
        ref = MediaRef(
            kind=_MEDIA_TYPES[kind],
            media_id=str(obj["id"]),
            mime_type=str(obj.get("mime_type") or "application/octet-stream"),
            caption=obj.get("caption"),
        )
        # La légende reste sur le média (elle sert à typer la pièce : « constat », « PV »...)
        # et n'est pas traitée comme une réponse à la question en cours.
        return WhatsAppInbound(sender, message_id, media=[ref])
    if kind == "location":
        loc = m.get("location") or {}
        try:
            lat, lon = float(loc["latitude"]), float(loc["longitude"])
        except (KeyError, TypeError, ValueError):
            return None
        label = ", ".join(str(loc[k]) for k in ("name", "address") if loc.get(k)) or None
        return WhatsAppInbound(
            sender, message_id, latitude=lat, longitude=lon, location_label=label
        )
    if kind == "interactive":
        inter = m.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return WhatsAppInbound(sender, message_id, text=reply.get("title"))
    if kind == "button":
        return WhatsAppInbound(sender, message_id, text=(m.get("button") or {}).get("text"))
    # Autres types (sticker, réaction, contacts...) : message vide, l'agent relance.
    return WhatsAppInbound(sender, message_id)


class WhatsAppClient(Protocol):
    def send_text(self, to: str, body: str) -> None: ...

    def download_media(self, media_id: str) -> tuple[bytes, str]: ...


class CloudApiClient:
    def __init__(
        self,
        *,
        access_token: str,
        phone_number_id: str,
        api_version: str,
        base_url: str = "https://graph.facebook.com",
        http: httpx.Client | None = None,
    ) -> None:
        self._token = access_token
        self._phone_number_id = phone_number_id
        self._root = f"{base_url.rstrip('/')}/{api_version}"
        self._http = http or httpx.Client(timeout=20.0)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def send_text(self, to: str, body: str) -> None:
        response = self._http.post(
            f"{self._root}/{self._phone_number_id}/messages",
            headers=self._headers(),
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": to,
                "type": "text",
                "text": {"preview_url": False, "body": body[:MAX_TEXT_CHARS]},
            },
        )
        response.raise_for_status()

    def download_media(self, media_id: str) -> tuple[bytes, str]:
        meta = self._http.get(f"{self._root}/{media_id}", headers=self._headers())
        meta.raise_for_status()
        info = meta.json()
        if int(info.get("file_size") or 0) > MAX_MEDIA_BYTES:
            raise ValueError("Média trop volumineux")
        content = self._http.get(str(info["url"]), headers=self._headers())
        content.raise_for_status()
        if len(content.content) > MAX_MEDIA_BYTES:
            raise ValueError("Média trop volumineux")
        mime = str(info.get("mime_type") or content.headers.get("content-type") or "")
        return content.content, mime or "application/octet-stream"


def to_inbound(wa: WhatsAppInbound, client: WhatsAppClient) -> InboundMessage:
    """Convertit en message normalisé, en téléchargeant les médias (ignorés si échec)."""
    media: list[InboundMedia] = []
    for ref in wa.media:
        try:
            data, mime = client.download_media(ref.media_id)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("Téléchargement du média %s impossible : %s", ref.media_id, exc)
            continue
        media.append(InboundMedia(ref.kind, mime or ref.mime_type, data, ref.caption))
    return InboundMessage(
        channel=Channel.WHATSAPP,
        sender_id=wa.sender_id,
        external_message_id=wa.message_id,
        text=wa.text,
        media=media,
        sender_phone=f"+{wa.sender_id}",
        latitude=wa.latitude,
        longitude=wa.longitude,
        location_label=wa.location_label,
    )
