"""Import CSV des contrats et lecture depuis la base."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from claimpilot.connectors.policy_import import parse_policies_csv
from claimpilot.main import create_app
from claimpilot.markets.base import MarketConfig, load_market
from claimpilot.models import PolicyStatus
from claimpilot.settings import Settings

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "contrats_exemple.csv"
HEADER = (
    "numero_police;produit;titulaire;telephone;immatriculation;date_debut;date_fin;"
    "statut;garantie;capital;franchise\n"
)


@pytest.fixture
def market() -> MarketConfig:
    return load_market("cima_ci")


def test_sample_file_parses(market: MarketConfig) -> None:
    result = parse_policies_csv(SAMPLE.read_text(encoding="utf-8"), market)
    assert result.errors == [] and result.rows == 5
    first, second = result.records
    assert first.policy_number == "CI-AUTO-0101" and first.holder_phone == "+2250700000101"
    assert first.vehicle_plate == "5678AB01" and first.status == PolicyStatus.ACTIVE
    dommages = next(c for c in first.coverages if c.guarantee_code == "DOMMAGES")
    assert dommages.sum_insured_minor == 6_000_000 and dommages.deductible_minor == 50_000
    assert second.holder_phone == "+2250700000102"
    assert second.guarantee_codes() == {"RC", "DR"}


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("P1;AUTO;A;123;;01/01/2027;31/12/2027;actif;RC;;", "Téléphone invalide"),
        ("P1;AUTO;A;0700000101;;01/01/2027;31/12/2027;actif;XYZ;;", "Garantie inconnue"),
        ("P1;AUTO;A;0700000101;;01/01/2027;31/12/2026;actif;RC;;", "date de fin"),
        ("P1;AUTO;A;0700000101;;2027-13-01;31/12/2027;actif;RC;;", "Date de début invalide"),
        ("P1;AUTO;A;0700000101;;01/01/2027;31/12/2027;dormant;RC;;", "Statut inconnu"),
        ("P1;AUTO;A;0700000101;;01/01/2027;31/12/2027;actif;DOMMAGES;12,5;", "Capital"),
        ("P1;AUTO;A;0700000101;;01/01/2027;31/12/2027;actif;DOMMAGES;-5;", "Capital"),
        (";AUTO;A;0700000101;;01/01/2027;31/12/2027;actif;RC;;", "Numéro de police manquant"),
    ],
)
def test_invalid_rows(market: MarketConfig, row: str, message: str) -> None:
    result = parse_policies_csv(HEADER + row + "\n", market)
    assert result.records == []
    assert len(result.errors) == 1 and result.errors[0].line == 2
    assert message in result.errors[0].message


def test_inconsistent_and_duplicate_rows(market: MarketConfig) -> None:
    rows = (
        "P1;AUTO;A;0700000101;;01/01/2027;31/12/2027;actif;RC;;\n"
        "P1;AUTO;B;0700000101;;01/01/2027;31/12/2027;actif;DR;;\n"
        "P1;AUTO;A;0700000101;;01/01/2027;31/12/2027;actif;RC;;\n"
    )
    result = parse_policies_csv(HEADER + rows, market)
    assert [e.line for e in result.errors] == [3, 4]
    assert "ligne 2" in result.errors[0].message and "en double" in result.errors[1].message
    assert result.records == []  # tout ou rien


def test_comma_separator_bom_and_accented_headers(market: MarketConfig) -> None:
    text = (
        "\ufeffNuméro_police,Produit,Titulaire,Téléphone,Date_début,Date_fin,Statut,Garantie\n"
        "p2,AUTO,A,+2250700000101,2027-01-01,2027-12-31,Résilié,rc\n"
    )
    result = parse_policies_csv(text, market)
    assert result.errors == []
    (rec,) = result.records
    assert rec.policy_number == "P2" and rec.status == PolicyStatus.CANCELLED
    assert rec.vehicle_plate is None and rec.coverages[0].guarantee_code == "RC"


def test_missing_columns(market: MarketConfig) -> None:
    result = parse_policies_csv("numero_police;titulaire\nP1;A\n", market)
    assert result.errors and "Colonnes manquantes" in result.errors[0].message


def _import(client: TestClient, body: bytes, dry_run: bool = False) -> dict[str, object]:
    r = client.post(
        "/admin/policies/import",
        params={"dry_run": dry_run},
        content=body,
        headers={"Content-Type": "text/csv"},
    )
    assert r.status_code == 200, r.text
    data: dict[str, object] = r.json()
    return data


def test_api_import_then_lookup(client: TestClient) -> None:
    body = SAMPLE.read_bytes()
    assert client.get("/policies/lookup", params={"number": "CI-AUTO-0101"}).status_code == 404

    dry = _import(client, body, dry_run=True)
    assert dry["policies"] == 2 and dry["created"] == 0 and dry["errors"] == []
    assert client.get("/policies/lookup", params={"number": "CI-AUTO-0101"}).status_code == 404

    assert _import(client, body)["created"] == 2
    assert _import(client, body)["unchanged"] == 2  # réimport idempotent

    changed = body.replace(b"6 000 000", b"7 000 000")
    result = _import(client, changed)
    assert result["updated"] == 1 and result["unchanged"] == 1

    found = client.get("/policies/lookup", params={"phone": "0700000101"}).json()
    assert [p["policy_number"] for p in found] == ["CI-AUTO-0101"]
    dommages = next(c for c in found[0]["coverages"] if c["guarantee_code"] == "DOMMAGES")
    assert dommages["sum_insured_minor"] == 7_000_000
    # Les contrats fictifs restent consultables en dev local.
    assert client.get("/policies/lookup", params={"number": "CI-AUTO-0001"}).status_code == 200


def test_api_import_rejects_invalid_file(client: TestClient) -> None:
    bad = (HEADER + "P1;AUTO;A;123;;01/01/2027;31/12/2027;actif;RC;;\n").encode()
    result = _import(client, bad)
    assert result["created"] == 0 and result["errors"] == [
        {"line": 2, "message": "Téléphone invalide pour le marché cima_ci : '123'"}
    ]
    r = client.post(
        "/admin/policies/import",
        content="é".encode("latin-1"),
        headers={"Content-Type": "text/csv"},
    )
    assert r.status_code == 422


def test_fixtures_disabled_outside_dev(settings: Settings) -> None:
    settings = settings.model_copy(update={"policy_fixtures": False})
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        assert client.get("/policies/lookup", params={"number": "CI-AUTO-0001"}).status_code == 404
