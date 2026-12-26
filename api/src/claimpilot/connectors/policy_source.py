"""Source des polices d'assurance.

`PolicySource` est l'interface que le cœur utilise. Implémentations prévues :
  - MockPolicySource : fixtures JSON du market pack (MVP)
  - CsvPolicySource / RestPolicySource : export ou API du logiciel métier de l'assureur
  - GuidewirePolicySource / DuckCreekPolicySource : version européenne
"""

import json
from datetime import date
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from claimpilot.markets.base import MarketConfig, normalize_phone, normalize_plate, pack_dir
from claimpilot.models import PolicyStatus


class CoverageRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    guarantee_code: str
    sum_insured_minor: int | None
    deductible_minor: int = 0


class PolicyRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    policy_number: str
    product_code: str
    holder_name: str
    holder_phone: str
    vehicle_plate: str | None
    start_date: date
    end_date: date
    status: PolicyStatus
    coverages: list[CoverageRecord]

    def in_force_on(self, day: date) -> bool:
        return self.status == PolicyStatus.ACTIVE and self.start_date <= day <= self.end_date

    def guarantee_codes(self) -> set[str]:
        return {c.guarantee_code for c in self.coverages}


class PolicySource(Protocol):
    def find_by_number(self, policy_number: str) -> PolicyRecord | None: ...

    def find_by_phone(self, phone: str) -> list[PolicyRecord]: ...

    def find_by_plate(self, plate: str) -> list[PolicyRecord]: ...


class MockPolicySource:
    def __init__(self, market: MarketConfig, records: list[PolicyRecord]) -> None:
        self._market = market
        self._records = records

    @classmethod
    def from_market(cls, market: MarketConfig) -> "MockPolicySource":
        path = pack_dir(market.code) / "fixtures" / "policies.json"
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        return cls(market, [PolicyRecord.model_validate(r) for r in raw])

    @property
    def records(self) -> list[PolicyRecord]:
        return list(self._records)

    def find_by_number(self, policy_number: str) -> PolicyRecord | None:
        wanted = policy_number.strip().upper()
        return next((r for r in self._records if r.policy_number.upper() == wanted), None)

    def find_by_phone(self, phone: str) -> list[PolicyRecord]:
        normalized = normalize_phone(self._market, phone)
        if normalized is None:
            return []
        return [r for r in self._records if r.holder_phone == normalized]

    def find_by_plate(self, plate: str) -> list[PolicyRecord]:
        wanted = normalize_plate(plate)
        return [
            r
            for r in self._records
            if r.vehicle_plate and normalize_plate(r.vehicle_plate) == wanted
        ]
