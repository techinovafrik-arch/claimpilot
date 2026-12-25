from datetime import date, time

import pytest

from claimpilot.core.extraction import ExtractionContext, RuleBasedExtractor, find_plate

CTX = ExtractionContext(today=date(2026, 12, 25), timezone="Africa/Abidjan")
rules = RuleBasedExtractor()


@pytest.mark.parametrize("text", ["oui", "Oui !", "OK", "d'accord", "c'est ça", "oui oui"])
def test_yes(text: str) -> None:
    assert rules.extract(text, CTX).answer == "yes"


@pytest.mark.parametrize("text", ["non", "Non.", "nan", "non merci"])
def test_no(text: str) -> None:
    assert rules.extract(text, CTX).answer == "no"


def test_free_text_has_no_answer() -> None:
    assert rules.extract("Cocody, boulevard Latrille", CTX).answer is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hier vers 18h30", date(2026, 12, 24)),
        ("avant-hier", date(2026, 12, 23)),
        ("ce matin", date(2026, 12, 25)),
        ("le 20/12/2026", date(2026, 12, 20)),
        ("le 20/12", date(2026, 12, 20)),
        ("le 3 décembre", date(2026, 12, 3)),
    ],
)
def test_dates(text: str, expected: date) -> None:
    assert rules.extract(text, CTX).occurred_date == expected


def test_time() -> None:
    assert rules.extract("hier vers 18h30", CTX).occurred_time == time(18, 30)
    assert rules.extract("à 7h", CTX).occurred_time == time(7, 0)
    assert rules.extract("à 14:05", CTX).occurred_time == time(14, 5)


def test_plate_and_policy() -> None:
    assert rules.extract("ma plaque 1234 AB 01", CTX).vehicle_plate == "1234AB01"
    assert rules.extract("contrat ci-auto-0001", CTX).policy_number == "CI-AUTO-0001"
    assert find_plate("AB-123-CD") == "AB123CD"


def test_date_is_not_a_plate() -> None:
    assert rules.extract("le 20/12/2026", CTX).vehicle_plate is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("il y a un blessé", True),
        ("mon passager est blessé à la jambe", True),
        ("pas de blessé", False),
        ("personne n'est blessé", False),
        ("aucun blessé heureusement", False),
        ("juste de la tôle froissée", None),
    ],
)
def test_injuries(text: str, expected: bool | None) -> None:
    assert rules.extract(text, CTX).has_injuries is expected


def test_no_certificate_reading_without_model() -> None:
    assert rules.read_certificate(b"...", "image/jpeg").found_facts() == set()
