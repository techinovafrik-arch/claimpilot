"""Import CSV des contrats (export du logiciel métier de l'assureur) et lecture en base.

Format : une ligne par garantie ; les lignes d'un même contrat se suivent ou non.
Séparateur « ; » (Excel français) ou « , », encodage UTF-8 (BOM accepté).

    numero_police;produit;titulaire;telephone;immatriculation;date_debut;date_fin;statut;garantie;capital;franchise
    CI-AUTO-0101;AUTO_TR;Koffi Yao;0700000101;1234AB01;01/01/2027;31/12/2027;actif;RC;;
    CI-AUTO-0101;AUTO_TR;Koffi Yao;0700000101;1234AB01;01/01/2027;31/12/2027;actif;DOMMAGES;8 000 000;50 000

Montants en unités de la devise du marché (FCFA, euros avec décimales).
L'import est tout ou rien : une seule ligne invalide et rien n'est enregistré.
"""

import csv
import io
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from claimpilot.audit import append_event
from claimpilot.connectors.policy_source import CoverageRecord, PolicyRecord, PolicySource
from claimpilot.markets.base import MarketConfig, normalize_phone, normalize_plate
from claimpilot.models import Coverage, Policy, PolicyStatus

MAX_ROWS = 50_000

COLUMNS = {
    "numero_police": "policy_number",
    "produit": "product_code",
    "titulaire": "holder_name",
    "telephone": "holder_phone",
    "immatriculation": "vehicle_plate",
    "date_debut": "start_date",
    "date_fin": "end_date",
    "statut": "status",
    "garantie": "guarantee_code",
    "capital": "sum_insured",
    "franchise": "deductible",
}
OPTIONAL = {"immatriculation", "capital", "franchise"}

STATUS_ALIASES = {
    "actif": PolicyStatus.ACTIVE,
    "active": PolicyStatus.ACTIVE,
    "en vigueur": PolicyStatus.ACTIVE,
    "suspendu": PolicyStatus.SUSPENDED,
    "suspended": PolicyStatus.SUSPENDED,
    "resilie": PolicyStatus.CANCELLED,
    "annule": PolicyStatus.CANCELLED,
    "cancelled": PolicyStatus.CANCELLED,
    "expire": PolicyStatus.EXPIRED,
    "expired": PolicyStatus.EXPIRED,
}


@dataclass(frozen=True)
class RowError:
    line: int
    message: str


@dataclass
class ParseResult:
    records: list[PolicyRecord] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    rows: int = 0


@dataclass(frozen=True)
class ImportSummary:
    created: int
    updated: int
    unchanged: int


def _plain(value: str) -> str:
    """Minuscules sans accents : « Téléphone » -> « telephone »."""
    decomposed = unicodedata.normalize("NFD", value.strip().lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).replace(" ", "_")


def _date(raw: str, label: str) -> date:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"{label} invalide : {raw!r} (attendu JJ/MM/AAAA ou AAAA-MM-JJ)")


def _amount(raw: str, label: str, minor_units: int) -> int | None:
    cleaned = raw.replace("\u00a0", "").replace("\u202f", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError(f"{label} invalide : {raw!r}") from None
    minor = value * (10**minor_units)
    if value < 0 or minor != minor.to_integral_value():
        raise ValueError(f"{label} invalide : {raw!r}")
    return int(minor)


def parse_policies_csv(text: str, market: MarketConfig) -> ParseResult:
    result = ParseResult()
    text = text.lstrip("\ufeff")
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [_plain(h) for h in next(reader)]
    except StopIteration:
        result.errors.append(RowError(1, "Fichier vide."))
        return result
    missing = [c for c in COLUMNS if c not in header and c not in OPTIONAL]
    if missing:
        result.errors.append(RowError(1, f"Colonnes manquantes : {', '.join(missing)}"))
        return result
    index = {COLUMNS[h]: i for i, h in enumerate(header) if h in COLUMNS}

    policies: dict[str, dict[str, object]] = {}
    first_seen: dict[str, int] = {}
    coverages: dict[str, list[CoverageRecord]] = {}
    for line, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue
        result.rows += 1
        if result.rows > MAX_ROWS:
            result.errors.append(RowError(line, f"Plus de {MAX_ROWS} lignes : découper le fichier."))
            break
        try:
            policy, coverage = _parse_row(row, index, market)
        except ValueError as exc:
            result.errors.append(RowError(line, str(exc)))
            continue
        number = str(policy["policy_number"])
        if number not in policies:
            policies[number], first_seen[number], coverages[number] = policy, line, []
        elif policies[number] != policy:
            result.errors.append(
                RowError(
                    line,
                    f"Contrat {number} : informations différentes de la ligne "
                    f"{first_seen[number]} (titulaire, dates, statut…).",
                )
            )
            continue
        if any(c.guarantee_code == coverage.guarantee_code for c in coverages[number]):
            result.errors.append(
                RowError(line, f"Contrat {number} : garantie {coverage.guarantee_code} en double.")
            )
            continue
        coverages[number].append(coverage)

    if not result.errors:
        result.records = [
            PolicyRecord.model_validate({**policy, "coverages": coverages[number]})
            for number, policy in policies.items()
        ]
    return result


def _parse_row(
    row: Sequence[str], index: dict[str, int], market: MarketConfig
) -> tuple[dict[str, object], CoverageRecord]:
    def cell(key: str) -> str:
        i = index.get(key)
        return row[i].strip() if i is not None and i < len(row) else ""

    def required(key: str, label: str, max_len: int) -> str:
        value = cell(key)
        if not value:
            raise ValueError(f"{label} manquant.")
        if len(value) > max_len:
            raise ValueError(f"{label} trop long ({max_len} caractères maximum).")
        return value

    number = required("policy_number", "Numéro de police", 64).upper()
    phone_raw = required("holder_phone", "Téléphone", 32)
    phone = normalize_phone(market, phone_raw)
    if phone is None:
        raise ValueError(f"Téléphone invalide pour le marché {market.code} : {phone_raw!r}")
    start = _date(required("start_date", "Date de début", 20), "Date de début")
    end = _date(required("end_date", "Date de fin", 20), "Date de fin")
    if end < start:
        raise ValueError("La date de fin précède la date de début.")
    status_raw = required("status", "Statut", 30)
    status = STATUS_ALIASES.get(_plain(status_raw).replace("_", " "))
    if status is None:
        raise ValueError(f"Statut inconnu : {status_raw!r} (actif, suspendu, résilié, expiré)")
    code = required("guarantee_code", "Garantie", 64).upper()
    if market.guarantee(code) is None:
        known = ", ".join(g.code for g in market.guarantees)
        raise ValueError(f"Garantie inconnue : {code} (connues : {known})")
    plate = cell("vehicle_plate")

    units = market.currency_minor_units
    policy: dict[str, object] = {
        "policy_number": number,
        "product_code": required("product_code", "Produit", 64),
        "holder_name": required("holder_name", "Titulaire", 200),
        "holder_phone": phone,
        "vehicle_plate": normalize_plate(plate) if plate else None,
        "start_date": start,
        "end_date": end,
        "status": status,
    }
    coverage = CoverageRecord(
        guarantee_code=code,
        sum_insured_minor=_amount(cell("sum_insured"), "Capital", units),
        deductible_minor=_amount(cell("deductible"), "Franchise", units) or 0,
    )
    return policy, coverage


# --- base de données -----------------------------------------------------------------------


def policy_to_record(p: Policy) -> PolicyRecord:
    return PolicyRecord(
        policy_number=p.policy_number,
        product_code=p.product_code,
        holder_name=p.holder_name,
        holder_phone=p.holder_phone,
        vehicle_plate=p.vehicle_plate,
        start_date=p.start_date,
        end_date=p.end_date,
        status=p.status,
        coverages=[
            CoverageRecord(
                guarantee_code=c.guarantee_code,
                sum_insured_minor=c.sum_insured_minor,
                deductible_minor=c.deductible_minor,
            )
            for c in sorted(p.coverages, key=lambda c: c.guarantee_code)
        ],
    )


def _sorted(rec: PolicyRecord) -> PolicyRecord:
    return rec.model_copy(
        update={"coverages": sorted(rec.coverages, key=lambda c: c.guarantee_code)}
    )


def store_policies(
    session: Session, records: Iterable[PolicyRecord], market: MarketConfig, *, actor: str
) -> ImportSummary:
    records = list(records)
    existing: dict[str, Policy] = {}
    numbers = [r.policy_number for r in records]
    for i in range(0, len(numbers), 500):
        for p in session.scalars(
            select(Policy)
            .options(selectinload(Policy.coverages))
            .where(Policy.market_code == market.code, Policy.policy_number.in_(numbers[i : i + 500]))
        ):
            existing[p.policy_number] = p

    created = updated = unchanged = 0
    for rec in records:
        policy = existing.get(rec.policy_number)
        if policy is not None and policy_to_record(policy) == _sorted(rec):
            unchanged += 1
            continue
        if policy is None:
            policy = Policy(market_code=market.code, policy_number=rec.policy_number)
            session.add(policy)
            created += 1
        else:
            updated += 1
        policy.product_code = rec.product_code
        policy.holder_name = rec.holder_name
        policy.holder_phone = rec.holder_phone
        policy.vehicle_plate = rec.vehicle_plate
        policy.start_date = rec.start_date
        policy.end_date = rec.end_date
        policy.status = rec.status
        policy.coverages = [
            Coverage(
                guarantee_code=c.guarantee_code,
                sum_insured_minor=c.sum_insured_minor,
                deductible_minor=c.deductible_minor,
                currency=market.currency,
            )
            for c in rec.coverages
        ]
    session.flush()
    summary = ImportSummary(created=created, updated=updated, unchanged=unchanged)
    append_event(
        session,
        actor=actor,
        action="policies.imported",
        entity_type="policy",
        payload={"created": created, "updated": updated, "unchanged": unchanged},
    )
    return summary


class DbPolicySource:
    """Contrats importés en base (CSV aujourd'hui, connecteur SI de l'assureur demain)."""

    def __init__(self, session_factory: sessionmaker[Session], market: MarketConfig) -> None:
        self._factory = session_factory
        self._market = market

    def _find(self, *where: object) -> list[PolicyRecord]:
        with self._factory() as s:
            rows = s.scalars(
                select(Policy)
                .options(selectinload(Policy.coverages))
                .where(Policy.market_code == self._market.code, *where)  # type: ignore[arg-type]
                .order_by(Policy.policy_number)
            ).all()
            return [policy_to_record(p) for p in rows]

    def find_by_number(self, policy_number: str) -> PolicyRecord | None:
        found = self._find(Policy.policy_number == policy_number.strip().upper())
        return found[0] if found else None

    def find_by_phone(self, phone: str) -> list[PolicyRecord]:
        normalized = normalize_phone(self._market, phone)
        return self._find(Policy.holder_phone == normalized) if normalized else []

    def find_by_plate(self, plate: str) -> list[PolicyRecord]:
        return self._find(Policy.vehicle_plate == normalize_plate(plate))


class ChainedPolicySource:
    """Interroge plusieurs sources dans l'ordre (la première qui connaît un contrat gagne)."""

    def __init__(self, sources: Sequence[PolicySource]) -> None:
        self._sources = list(sources)

    def find_by_number(self, policy_number: str) -> PolicyRecord | None:
        for source in self._sources:
            found = source.find_by_number(policy_number)
            if found is not None:
                return found
        return None

    def _merge(self, results: Iterable[list[PolicyRecord]]) -> list[PolicyRecord]:
        seen: dict[str, PolicyRecord] = {}
        for records in results:
            for rec in records:
                seen.setdefault(rec.policy_number, rec)
        return list(seen.values())

    def find_by_phone(self, phone: str) -> list[PolicyRecord]:
        return self._merge(s.find_by_phone(phone) for s in self._sources)

    def find_by_plate(self, plate: str) -> list[PolicyRecord]:
        return self._merge(s.find_by_plate(plate) for s in self._sources)
