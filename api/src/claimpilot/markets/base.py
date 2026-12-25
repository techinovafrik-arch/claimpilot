"""Chargement et validation des market packs.

Un market pack est un dossier `packs/<code>/` contenant :
  - market.yaml           : configuration du marché (validée par MarketConfig)
  - fixtures/policies.json: polices fictives pour le connecteur mock (optionnel)

Ajouter un pays = ajouter un dossier, sans toucher au cœur.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from claimpilot.models import Channel, LossType

PACKS_DIR = Path(__file__).parent / "packs"
LOCAL_DEV_REGION = "local-dev"

Status = Literal["active", "planned"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LocaleSpec(_Strict):
    code: str
    label: str
    status: Status


class ChannelSpec(_Strict):
    channel: Channel
    status: Status


class PhoneFormat(_Strict):
    country_code: str = Field(pattern=r"^\d{1,3}$")
    subscriber_length: int = Field(gt=0)
    trunk_prefix: str | None = None  # ex. "0" en France ; aucun en Côte d'Ivoire


class DataProtection(_Strict):
    law: str
    authority: str
    allowed_hosting_regions: list[str] = Field(min_length=1)
    cross_border_transfer: Literal["allowed", "adequacy_only", "requires_authority_authorization"]
    retention_days: int = Field(gt=0)
    # Déclarations commencées mais jamais envoyées : conservées moins longtemps.
    draft_retention_days: int = Field(default=90, gt=0)
    notes: str | None = None


class EscalationRules(_Strict):
    always_on_injury: bool = True
    always_on_disputed_liability: bool = True
    amount_threshold_minor: int = Field(gt=0)
    fraud_score_threshold: float = Field(ge=0, le=1)
    min_ai_confidence: float = Field(ge=0, le=1)


class Guarantee(_Strict):
    code: str
    label: str
    mandatory: bool = False
    default_deductible_minor: int = Field(default=0, ge=0)


class Regulation(_Strict):
    framework: str
    regulator: str
    claim_declaration_deadline_working_days: int = Field(gt=0)
    inter_insurer_convention: str | None = None
    cross_border_scheme: str | None = None
    to_validate_by_counsel: bool = True


class MarketConfig(_Strict):
    code: str
    enabled: bool
    name: str
    country_iso: str = Field(pattern=r"^[A-Z]{2}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    currency_minor_units: int = Field(ge=0, le=3)
    timezone: str
    default_locale: str
    locales: list[LocaleSpec] = Field(min_length=1)
    channels: list[ChannelSpec] = Field(min_length=1)
    phone: PhoneFormat
    regulation: Regulation
    data_protection: DataProtection
    escalation: EscalationRules
    guarantees: list[Guarantee] = Field(min_length=1)
    transparency_notice: dict[str, str]
    # Message de sécurité envoyé dès qu'il y a des blessés (numéros d'urgence locaux).
    emergency_notice: dict[str, str]
    # Mots qui déclenchent le transfert vers un conseiller humain, à tout moment.
    handoff_keywords: list[str] = Field(min_length=1)
    # Garanties qui peuvent indemniser les dommages du véhicule assuré, par type de sinistre
    # (clé = LossType). La RC couvre les dommages causés aux tiers, pas ceux de l'assuré.
    loss_type_guarantees: dict[LossType, list[str]]
    # Voie rapide (interrupteur du pilote) : étapes suivantes envoyées à l'assuré d'un
    # sinistre simple et couvert, par langue puis par type de sinistre (clé "default"
    # obligatoire). Vide = pas de voie rapide sur ce marché.
    fast_track_next_steps: dict[str, dict[str, str]] = Field(default_factory=dict)

    @field_validator("transparency_notice", "emergency_notice")
    @classmethod
    def _notice_not_empty(cls, v: dict[str, str]) -> dict[str, str]:
        if not v or any(not text.strip() for text in v.values()):
            raise ValueError("le message doit contenir au moins un texte non vide")
        return v

    def model_post_init(self, __context: object) -> None:
        locale_codes = {loc.code for loc in self.locales}
        if self.default_locale not in locale_codes:
            raise ValueError(f"default_locale {self.default_locale!r} absent de locales")
        for name in ("transparency_notice", "emergency_notice"):
            if self.default_locale not in getattr(self, name):
                raise ValueError(f"{name} doit couvrir default_locale")
        known = {g.code for g in self.guarantees}
        missing_types = set(LossType) - set(self.loss_type_guarantees)
        if missing_types:
            raise ValueError(f"loss_type_guarantees incomplet : {sorted(missing_types)}")
        for loss_type, codes in self.loss_type_guarantees.items():
            unknown = set(codes) - known
            if unknown:
                raise ValueError(f"loss_type_guarantees[{loss_type}] : inconnues {unknown}")
        if self.fast_track_next_steps:
            steps = self.fast_track_next_steps.get(self.default_locale)
            if not steps or not steps.get("default", "").strip():
                raise ValueError("fast_track_next_steps doit avoir 'default' pour default_locale")
            allowed = {"default", *(t.value for t in LossType)}
            for locale, by_type in self.fast_track_next_steps.items():
                if set(by_type) - allowed:
                    raise ValueError(f"fast_track_next_steps[{locale}] : clés inconnues")

    def next_steps(self, loss_type: LossType | None, locale: str | None = None) -> str | None:
        """Texte de voie rapide pour ce type de sinistre, ou None si le marché n'en a pas."""
        by_type = self.fast_track_next_steps.get(
            locale or self.default_locale
        ) or self.fast_track_next_steps.get(self.default_locale)
        if not by_type:
            return None
        return by_type.get(loss_type.value if loss_type else "default") or by_type["default"]

    def guarantee(self, code: str) -> Guarantee | None:
        return next((g for g in self.guarantees if g.code == code), None)

    @property
    def active_channels(self) -> list[Channel]:
        return [c.channel for c in self.channels if c.status == "active"]

    def notice(self, locale: str | None = None) -> str:
        return self.transparency_notice.get(
            locale or self.default_locale, self.transparency_notice[self.default_locale]
        )

    def emergency(self, locale: str | None = None) -> str:
        return self.emergency_notice.get(
            locale or self.default_locale, self.emergency_notice[self.default_locale]
        )

    def wants_handoff(self, text: str) -> bool:
        words = set(re.findall(r"[\wÀ-ÿ']+", text.lower()))
        return any(k.lower() in words for k in self.handoff_keywords)


class MarketNotFoundError(LookupError):
    pass


def list_market_codes() -> list[str]:
    return sorted(p.name for p in PACKS_DIR.iterdir() if (p / "market.yaml").is_file())


def pack_dir(code: str) -> Path:
    path = PACKS_DIR / code
    if not re.fullmatch(r"[a-z0-9_]+", code) or not (path / "market.yaml").is_file():
        raise MarketNotFoundError(f"Market pack inconnu : {code!r}")
    return path


@lru_cache
def load_market(code: str) -> MarketConfig:
    raw = yaml.safe_load((pack_dir(code) / "market.yaml").read_text(encoding="utf-8"))
    config = MarketConfig.model_validate(raw)
    if config.code != code:
        raise ValueError(f"market.yaml déclare code={config.code!r} dans le dossier {code!r}")
    return config


def check_hosting(market: MarketConfig, region: str) -> list[str]:
    """Renvoie la liste des problèmes de conformité d'hébergement (vide = conforme)."""
    if region == LOCAL_DEV_REGION:
        return []
    if region not in market.data_protection.allowed_hosting_regions:
        return [
            f"Région d'hébergement {region!r} non autorisée pour {market.code} "
            f"(autorisées : {', '.join(market.data_protection.allowed_hosting_regions)} ; "
            f"cadre : {market.data_protection.law})"
        ]
    return []


def normalize_phone(market: MarketConfig, raw: str) -> str | None:
    """Normalise un numéro au format E.164 selon le marché, ou None s'il est invalide."""
    fmt = market.phone
    stripped = raw.strip()
    digits = re.sub(r"\D", "", stripped)
    international = stripped.startswith("+")
    if digits.startswith("00"):
        digits, international = digits[2:], True
    cc = fmt.country_code
    if international or (
        digits.startswith(cc) and len(digits) == len(cc) + fmt.subscriber_length
    ):
        if not digits.startswith(cc):
            return None
        subscriber = digits[len(cc) :]
    else:
        subscriber = digits
        trunk = fmt.trunk_prefix
        if (
            trunk
            and subscriber.startswith(trunk)
            and len(subscriber) == fmt.subscriber_length + len(trunk)
        ):
            subscriber = subscriber[len(trunk) :]
    if len(subscriber) != fmt.subscriber_length:
        return None
    return f"+{cc}{subscriber}"


def normalize_plate(raw: str) -> str:
    """Immatriculation comparable : majuscules, sans espaces ni tirets."""
    return re.sub(r"[\s\-.]", "", raw).upper()
