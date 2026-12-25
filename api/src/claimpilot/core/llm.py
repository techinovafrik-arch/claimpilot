"""Appel à l'API Claude avec sortie JSON structurée, partagé par l'extraction et la vision.

Renvoie le dict produit par le modèle, ou None en cas d'erreur, de refus ou de sortie
invalide : l'appelant se rabat alors sur un comportement déterministe (règles, ou
« à examiner par un gestionnaire »). Aucune exception ne remonte jusqu'à la conversation.
"""

import base64
import json
import logging
from typing import Any

import anthropic

logger = logging.getLogger("claimpilot.llm")

IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
PDF_TYPE = "application/pdf"
REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def media_block(data: bytes, mime_type: str) -> dict[str, Any] | None:
    """Bloc image ou PDF pour l'API ; None si le type n'est pas lisible par le modèle."""
    mime = mime_type.split(";")[0].strip().lower()
    encoded = base64.b64encode(data).decode("ascii")
    if mime in IMAGE_TYPES:
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}}
    if mime == PDF_TYPE:
        return {
            "type": "document",
            "source": {"type": "base64", "media_type": PDF_TYPE, "data": encoded},
        }
    return None


def structured_call(
    client: anthropic.Anthropic,
    *,
    model: str,
    effort: str,
    system: str,
    content: list[dict[str, Any]],
    schema: dict[str, Any],
    use_refusal_fallbacks: bool = True,
    max_tokens: int = 8000,
) -> dict[str, Any] | None:
    messages: Any = [{"role": "user", "content": content}]
    output_config: Any = {"effort": effort, "format": {"type": "json_schema", "schema": schema}}
    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            output_config=output_config,
            # Repli côté serveur si un classifieur de sécurité refuse la requête.
            betas=[REFUSAL_FALLBACK_BETA] if use_refusal_fallbacks else anthropic.omit,
            fallbacks="default" if use_refusal_fallbacks else anthropic.omit,
        )
    except anthropic.APIStatusError as exc:
        logger.warning("API Claude : erreur %s", exc.status_code)
        return None
    except anthropic.APIConnectionError:
        logger.warning("API Claude injoignable")
        return None

    if response.stop_reason in ("refusal", "max_tokens"):
        logger.warning("Réponse interrompue (stop_reason=%s)", response.stop_reason)
        return None
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        return None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Sortie JSON invalide")
        return None
    return raw if isinstance(raw, dict) else None


def nullable(json_type: str, description: str, **extra: Any) -> dict[str, Any]:
    return {"anyOf": [{"type": json_type, **extra}, {"type": "null"}], "description": description}


def strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    """Objet JSON Schema strict : tous les champs requis, aucun champ en plus."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
