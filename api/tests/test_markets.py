import pytest
import yaml
from pydantic import ValidationError

from claimpilot.markets.base import (
    MarketConfig,
    MarketNotFoundError,
    check_hosting,
    list_market_codes,
    load_market,
    normalize_phone,
    normalize_plate,
    pack_dir,
)
from claimpilot.models import Channel


@pytest.mark.parametrize("code", list_market_codes())
def test_every_pack_is_valid(code: str) -> None:
    market = load_market(code)
    assert market.code == code
    assert market.notice()


def test_known_packs_present() -> None:
    assert {"cima_ci", "eu_fr"} <= set(list_market_codes())


def test_cima_ci_specifics() -> None:
    m = load_market("cima_ci")
    assert m.enabled
    assert (m.currency, m.currency_minor_units, m.timezone) == ("XOF", 0, "Africa/Abidjan")
    assert Channel.WHATSAPP in m.active_channels
    assert Channel.VOICE not in m.active_channels
    assert "intelligence artificielle" in m.notice()
    assert m.data_protection.authority == "ARTCI"
    assert any(g.code == "RC" and g.mandatory for g in m.guarantees)


def test_eu_fr_prepared_but_disabled() -> None:
    m = load_market("eu_fr")
    assert not m.enabled
    assert m.currency == "EUR"
    assert m.regulation.inter_insurer_convention == "IRSA"


@pytest.mark.parametrize("code", ["inconnu", "../cima_ci", "CIMA_CI"])
def test_unknown_or_unsafe_market_code(code: str) -> None:
    with pytest.raises(MarketNotFoundError):
        load_market(code)


def test_invalid_config_rejected() -> None:
    raw = yaml.safe_load((pack_dir("cima_ci") / "market.yaml").read_text(encoding="utf-8"))
    raw["default_locale"] = "en-US"
    with pytest.raises(ValidationError):
        MarketConfig.model_validate(raw)


def test_unknown_field_rejected() -> None:
    raw = yaml.safe_load((pack_dir("cima_ci") / "market.yaml").read_text(encoding="utf-8"))
    raw["typo_field"] = True
    with pytest.raises(ValidationError):
        MarketConfig.model_validate(raw)


def test_check_hosting() -> None:
    ci = load_market("cima_ci")
    assert check_hosting(ci, "local-dev") == []
    assert check_hosting(ci, "ci-abidjan") == []
    issues = check_hosting(ci, "eu-west-3")
    assert len(issues) == 1 and "2013-450" in issues[0]


@pytest.mark.parametrize(
    "raw",
    ["07 00 00 00 01", "+225 07 00 00 00 01", "002250700000001", "2250700000001", "07-00-00-00-01"],
)
def test_normalize_phone_ci(raw: str) -> None:
    assert normalize_phone(load_market("cima_ci"), raw) == "+2250700000001"


@pytest.mark.parametrize("raw", ["12345", "+33612345678", "", "07000000011"])
def test_normalize_phone_ci_invalid(raw: str) -> None:
    assert normalize_phone(load_market("cima_ci"), raw) is None


@pytest.mark.parametrize("raw", ["06 12 34 56 78", "+33 6 12 34 56 78", "0033612345678"])
def test_normalize_phone_fr(raw: str) -> None:
    assert normalize_phone(load_market("eu_fr"), raw) == "+33612345678"


def test_normalize_plate() -> None:
    assert normalize_plate(" 1234 ab-01 ") == "1234AB01"
