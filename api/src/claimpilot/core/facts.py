"""Faits extraits d'un message de l'assuré, et leur schéma JSON pour les sorties structurées."""

from datetime import date, time
from typing import Any, Literal

from pydantic import BaseModel, ValidationError, field_validator

from claimpilot.models import LossType


class ClaimFacts(BaseModel):
    policy_number: str | None = None
    vehicle_plate: str | None = None
    occurred_date: date | None = None
    occurred_time: time | None = None
    location_text: str | None = None
    description: str | None = None
    has_injuries: bool | None = None
    third_party_involved: bool | None = None
    third_party_plate: str | None = None
    police_report: bool | None = None
    vehicle_drivable: bool | None = None
    foreign_vehicle: bool | None = None
    loss_type: LossType | None = None
    answer: Literal["yes", "no"] | None = None
    wants_human: bool = False

    @field_validator(
        "policy_number",
        "vehicle_plate",
        "location_text",
        "description",
        "third_party_plate",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v

    @classmethod
    def lenient(cls, raw: dict[str, Any]) -> "ClaimFacts":
        """Garde chaque champ valide et ignore les autres (sortie de modèle)."""
        clean: dict[str, Any] = {}
        for name in cls.model_fields:
            value = raw.get(name)
            if value is None:
                continue
            try:
                cls.model_validate({name: value})
            except ValidationError:
                continue
            clean[name] = value
        return cls.model_validate(clean)

    def found_facts(self) -> set[str]:
        """Champs factuels renseignés (hors réponse oui/non et demande d'humain)."""
        return {
            name
            for name, value in self
            if value is not None and name not in {"answer", "wants_human"}
        }


def _nullable(json_type: str, description: str, **extra: Any) -> dict[str, Any]:
    return {
        "anyOf": [{"type": json_type, **extra}, {"type": "null"}],
        "description": description,
    }


FACTS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "policy_number": _nullable("string", "Numéro de police / contrat d'assurance."),
        "vehicle_plate": _nullable("string", "Immatriculation du véhicule de l'assuré."),
        "occurred_date": _nullable("string", "Date du sinistre, format AAAA-MM-JJ."),
        "occurred_time": _nullable("string", "Heure du sinistre, format HH:MM sur 24 h."),
        "location_text": _nullable("string", "Lieu du sinistre (ville, quartier, rue, repère)."),
        "description": _nullable(
            "string", "Résumé neutre et factuel des circonstances, 1 à 3 phrases."
        ),
        "has_injuries": _nullable("boolean", "Y a-t-il des blessés ?"),
        "third_party_involved": _nullable(
            "boolean", "Un autre véhicule ou une autre personne est-il impliqué ?"
        ),
        "third_party_plate": _nullable("string", "Immatriculation du véhicule tiers."),
        "police_report": _nullable(
            "boolean", "Un constat amiable ou un procès-verbal a-t-il été établi ?"
        ),
        "vehicle_drivable": _nullable("boolean", "Le véhicule de l'assuré peut-il rouler ?"),
        "foreign_vehicle": _nullable(
            "boolean", "Un véhicule immatriculé à l'étranger est-il impliqué ?"
        ),
        "loss_type": _nullable(
            "string",
            "Nature du sinistre, si elle est claire.",
            enum=[t.value for t in LossType],
        ),
        "answer": _nullable(
            "string", "Réponse à une question fermée : yes ou no.", enum=["yes", "no"]
        ),
        "wants_human": {
            "type": "boolean",
            "description": "L'assuré demande explicitement à parler à un humain.",
        },
    },
    "required": [
        "policy_number",
        "vehicle_plate",
        "occurred_date",
        "occurred_time",
        "location_text",
        "description",
        "has_injuries",
        "third_party_involved",
        "third_party_plate",
        "police_report",
        "vehicle_drivable",
        "foreign_vehicle",
        "loss_type",
        "answer",
        "wants_human",
    ],
    "additionalProperties": False,
}
