"""Configuration de l'application, lue depuis l'environnement (préfixe CLAIMPILOT_)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_DEV_REGION = "local-dev"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CLAIMPILOT_", env_file=".env", extra="ignore")

    # Marché actif : nom d'un dossier de src/claimpilot/markets/packs/
    market: str = "cima_ci"
    # SQLite par défaut pour le dev local ; Postgres en environnement déployé.
    database_url: str = "sqlite:///./claimpilot.db"
    # Région d'hébergement effective, comparée aux régions autorisées par le market pack.
    hosting_region: str = LOCAL_DEV_REGION
    # Si vrai, l'app refuse de démarrer quand l'hébergement viole la politique du marché.
    strict_hosting: bool = False
    # Dossier des pièces jointes (stockage local ; S3 / MinIO plus tard).
    storage_dir: Path = Path("./storage")

    # Extraction : "rules" (hors ligne) ou "claude" (API Claude, repli sur les règles).
    # Identifiants Claude : `ant auth login` en local, ou ANTHROPIC_API_KEY sur un serveur.
    extractor: Literal["rules", "claude"] = "rules"
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high"] = "low"
    # Analyse des photos et documents : "none" (tout part en revue humaine) ou "claude".
    vision: Literal["none", "claude"] = "none"
    vision_effort: Literal["low", "medium", "high"] = "medium"

    # Clé des gestionnaires pour les actions du back-office (validation, re-triage).
    # Sans clé : autorisé seulement en local-dev. Authentification complète en Phase 3.
    handler_api_key: SecretStr | None = None

    # WhatsApp Cloud API (Meta). Sans app secret, le webhook refuse les messages.
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_app_secret: SecretStr | None = None
    whatsapp_access_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_api_version: str = "v23.0"

    # Canal de démo /dev/chat. None = activé seulement en local-dev.
    enable_dev_chat: bool | None = None

    @field_validator(
        "handler_api_key",
        "whatsapp_verify_token",
        "whatsapp_app_secret",
        "whatsapp_access_token",
        "whatsapp_phone_number_id",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        """Une ligne `CLE=` vide dans .env vaut « non configuré », jamais un secret vide.

        Sinon un jeton de vérification vide accepterait `hub.verify_token=` et une clé
        d'application vide permettrait de signer de faux webhooks.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def dev_chat_enabled(self) -> bool:
        if self.enable_dev_chat is None:
            return self.hosting_region == LOCAL_DEV_REGION
        return self.enable_dev_chat


@lru_cache
def get_settings() -> Settings:
    return Settings()
