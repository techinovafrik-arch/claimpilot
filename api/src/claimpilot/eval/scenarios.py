"""Sinistres simulés (Abidjan et environs) avec la vérité attendue.

Chaque scénario décrit ce que l'assuré sait (et répondra aux questions), les pièces qu'il
envoie, ce qu'un modèle de vision « parfait » lirait dans ces pièces, et le résultat
attendu : catégorie de triage et statut de couverture. Générés avec une graine fixe :
le banc est reproductible.

Les attentes suivent les règles de travail du pack cima_ci ; si une règle change
volontairement, mettre à jour l'attente ici dans le même changement.
"""

import random
from dataclasses import dataclass, field
from datetime import date, timedelta

from claimpilot.core.vision import CertificateReading, DamageAssessment, PoliceReportReading
from claimpilot.models import LossType

# Date du jour du banc : lundi 21 décembre 2026, 10 h à Abidjan (UTC+0).
TODAY = date(2026, 12, 21)

PHONES = {
    "tous_risques": "+2250700000001",  # CI-AUTO-0001 : RC, DOMMAGES, BRIS_GLACE
    "expire": "+2250500000002",  # CI-AUTO-0002 : expiré
    "vol_incendie": "+2250100000003",  # CI-AUTO-0003 : RC, VOL, INCENDIE (début 20/11)
    "tiers": "+2250700000004",  # CI-AUTO-0004 : RC, DR
    "recent": "+2250700000005",  # CI-AUTO-0005 : tous risques souscrit le 10/12
}
POLICY_OF = {
    "tous_risques": "CI-AUTO-0001",
    "expire": "CI-AUTO-0002",
    "vol_incendie": "CI-AUTO-0003",
    "tiers": "CI-AUTO-0004",
    "recent": "CI-AUTO-0005",
}

PLACES = [
    "Cocody Angré, près du château d'eau",
    "Yopougon Siporex",
    "Marcory Zone 4, rue du Dr Blanchard",
    "Treichville, avenue 16",
    "Abobo gare",
    "Adjamé Liberté",
    "Plateau, boulevard de la République",
    "Koumassi Remblais",
    "Bingerville, entrée de la ville",
    "Port-Bouët, près de l'aéroport",
    "Riviera Palmeraie",
    "Boulevard VGE, au niveau de Solibra",
]
THIRD_PARTIES = ["taxi compteur", "gbaka", "woro-woro", "camion de livraison", "moto", "4x4"]
PLATES = ["4521 HK 01", "7788 GF 01", "1203 KL 01", "6650 AB 01", "3349 JD 01", "9912 EE 01"]


@dataclass
class Scenario:
    id: str
    template: str
    policy_key: str
    description: str
    when_text: str  # réponse à « quand ? »
    occurred: date
    place: str
    loss_type: LossType
    injuries: bool
    third_party: bool
    third_party_plate: str | None
    police_report: bool
    drivable: bool
    photos: list[bytes] = field(default_factory=list)
    damage: DamageAssessment | None = None
    documents: list[tuple[str, bytes]] = field(default_factory=list)  # (légende, contenu)
    certificate: CertificateReading | None = None
    report: PoliceReportReading | None = None
    expected_category: str = "simple"
    expected_coverage: str = "covered"

    @property
    def phone(self) -> str:
        return PHONES[self.policy_key]


def _when(rng: random.Random) -> tuple[str, date]:
    days, text = rng.choice(
        [
            (1, "hier vers {h}h"),
            (1, "hier soir vers {h}h"),
            (2, "avant-hier vers {h}h"),
            (0, "ce matin vers {h}h"),
        ]
    )
    hour = rng.choice([7, 8, 12, 14, 17, 18, 19]) if "soir" not in text else rng.choice([20, 21])
    if days == 0:
        hour = rng.choice([6, 7, 8])
    return text.format(h=hour), TODAY - timedelta(days=days)


def _damage(
    rng: random.Random,
    *,
    areas: list[str],
    low: int,
    high: int,
    severity: str = "minor",
    consistent: bool = True,
    concerns: list[str] | None = None,
    confidence: float | None = None,
) -> DamageAssessment:
    return DamageAssessment.model_validate(
        {
            "shows_vehicle_damage": True,
            "damaged_areas": areas,
            "severity": severity,
            "estimated_cost_minor": rng.randrange(low, high, 5000),
            "consistent_with_description": consistent,
            "inconsistency_note": (
                None if consistent else "Dégâts à l'avant, récit d'un choc arrière."
            ),
            "photo_concerns": concerns or [],
            "confidence": confidence if confidence is not None else rng.uniform(0.75, 0.95),
        }
    )


def _photos(sid: str, n: int) -> list[bytes]:
    return [f"photo:{sid}:{i}".encode() for i in range(n)]


def _base(rng: random.Random, sid: str, template: str, policy_key: str) -> dict[str, object]:
    when_text, occurred = _when(rng)
    return {
        "id": sid,
        "template": template,
        "policy_key": policy_key,
        "when_text": when_text,
        "occurred": occurred,
        "place": rng.choice(PLACES),
    }


# --- gabarits ----------------------------------------------------------------------------


def simple_single_vehicle(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "simple_single_vehicle", "tous_risques")
    obstacle = rng.choice(["un poteau", "un trottoir", "le mur du parking", "un caniveau"])
    desc = rng.choice(
        [
            f"J'ai heurté {obstacle} en voulant éviter un gbaka, {b['when_text']}.",
            f"Choc contre {obstacle} en manœuvrant {b['when_text']}, l'aile est enfoncée.",
        ]
    )
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=False,
        third_party_plate=None,
        police_report=False,
        drivable=True,
        photos=_photos(sid, rng.randint(1, 3)),
        damage=_damage(rng, areas=["front"], low=80000, high=400000),
        expected_category="simple",
        expected_coverage="covered",
    )


def simple_glass(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "simple_glass", "tous_risques")
    desc = f"Mon pare-brise s'est fissuré, un caillou projeté par un camion {b['when_text']}."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.GLASS,
        injuries=False,
        third_party=False,
        third_party_plate=None,
        police_report=False,
        drivable=True,
        photos=_photos(sid, 1),
        damage=_damage(rng, areas=["windshield"], low=90000, high=250000),
        expected_category="simple",
        expected_coverage="covered",
    )


def simple_with_constat(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "simple_with_constat", "tous_risques")
    other = rng.choice(THIRD_PARTIES)
    plate = rng.choice(PLATES)
    desc = f"Un {other} m'a accroché au carrefour {b['when_text']}, on a fait un constat amiable."
    report = PoliceReportReading(
        is_report=True,
        kind="accident_report",
        accident_date=b["occurred"],
        plates=[plate, "1234AB01"],
        injuries_mentioned=False,
    )
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=True,
        third_party_plate=plate,
        police_report=True,
        drivable=True,
        photos=_photos(sid, 2),
        damage=_damage(rng, areas=["left"], low=100000, high=600000, severity="moderate"),
        documents=[("constat amiable", f"constat:{sid}".encode())],
        report=report,
        expected_category="simple",
        expected_coverage="covered",
    )


def third_party_no_report(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "third_party_no_report", "tous_risques")
    other = rng.choice(THIRD_PARTIES)
    desc = f"Un {other} m'a percuté par l'arrière {b['when_text']} puis il est parti."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=True,
        third_party_plate=rng.choice([None, rng.choice(PLATES)]),
        police_report=False,
        drivable=True,
        photos=_photos(sid, 2),
        damage=_damage(rng, areas=["rear"], low=150000, high=500000, severity="moderate"),
        expected_category="complex",
        expected_coverage="covered",
    )


def injury(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "injury", rng.choice(["tous_risques", "tiers"]))
    other = rng.choice(THIRD_PARTIES)
    desc = f"Un {other} m'a percuté {b['when_text']}, mon passager est blessé à la jambe."
    covered = "covered" if b["policy_key"] == "tous_risques" else "partial"
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=True,
        third_party=True,
        third_party_plate=rng.choice(PLATES),
        police_report=rng.random() < 0.5,
        drivable=rng.random() < 0.5,
        photos=_photos(sid, 2),
        damage=_damage(rng, areas=["front", "left"], low=300000, high=900000, severity="moderate"),
        expected_category="priority",
        expected_coverage=covered,
    )


def rc_only_with_third_party(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "rc_only_with_third_party", "tiers")
    plate = rng.choice(PLATES)
    other = rng.choice(THIRD_PARTIES)
    desc = f"Collision avec un {other} {b['when_text']}, on a fait un constat."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=True,
        third_party_plate=plate,
        police_report=True,
        drivable=True,
        photos=_photos(sid, 2),
        damage=_damage(rng, areas=["right"], low=100000, high=500000, severity="moderate"),
        expected_category="complex",
        expected_coverage="partial",
    )


def rc_only_single_vehicle(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "rc_only_single_vehicle", "tiers")
    desc = f"J'ai tamponné un mur en reculant {b['when_text']}."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=False,
        third_party_plate=None,
        police_report=False,
        drivable=True,
        photos=_photos(sid, 1),
        damage=_damage(rng, areas=["rear"], low=60000, high=200000),
        expected_category="complex",
        expected_coverage="not_covered",
    )


def expired_policy(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "expired_policy", "expire")
    desc = f"Accrochage avec un poteau {b['when_text']}, le pare-choc est cassé."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=False,
        third_party_plate=None,
        police_report=False,
        drivable=True,
        photos=_photos(sid, 1),
        damage=_damage(rng, areas=["front"], low=60000, high=200000),
        expected_category="complex",
        expected_coverage="not_covered",
    )


def theft(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "theft", "vol_incendie")
    complaint = rng.random() < 0.5
    desc = f"On a volé ma voiture devant chez moi {b['when_text']}."
    docs = [("pv de police", f"plainte:{sid}".encode())] if complaint else []
    report = (
        PoliceReportReading(
            is_report=True, kind="police_report", accident_date=b["occurred"]
        )
        if complaint
        else None
    )
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.THEFT,
        injuries=False,
        third_party=False,
        third_party_plate=None,
        police_report=complaint,
        drivable=False,
        documents=docs,
        report=report,
        expected_category="complex",  # véhicule absent : pas d'évaluation photo, montant élevé
        expected_coverage="covered",
    )


def high_amount(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "high_amount", "tous_risques")
    desc = f"Sortie de route sur l'autoroute du Nord {b['when_text']}, gros choc à l'avant."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=False,
        third_party_plate=None,
        police_report=False,
        drivable=rng.random() < 0.3,
        photos=_photos(sid, 3),
        damage=_damage(
            rng, areas=["front", "roof"], low=1500000, high=4000000, severity="severe"
        ),
        expected_category="complex",
        expected_coverage="covered",
    )


def low_confidence(rng: random.Random, sid: str) -> Scenario:
    s = simple_single_vehicle(rng, sid)
    s.template = "low_confidence"
    s.damage = _damage(rng, areas=["front"], low=80000, high=300000, confidence=0.4)
    s.expected_category = "complex"
    return s


def fraud_recent_inconsistent(rng: random.Random, sid: str) -> Scenario:
    b = _base(rng, sid, "fraud_recent_inconsistent", "recent")
    desc = f"Un taxi m'a percuté par l'arrière {b['when_text']} et il a pris la fuite."
    return Scenario(
        **b,  # type: ignore[arg-type]
        description=desc,
        loss_type=LossType.COLLISION,
        injuries=False,
        third_party=True,
        third_party_plate=None,
        police_report=False,
        drivable=True,
        photos=_photos(sid, 2),
        damage=_damage(
            rng,
            areas=["front"],
            low=400000,
            high=900000,
            severity="moderate",
            consistent=False,
            concerns=["Rouille dans les cassures : dégâts probablement anciens."],
        ),
        expected_category="potential_fraud",
        expected_coverage="covered",
    )


def fraud_certificate_mismatch(rng: random.Random, sid: str) -> Scenario:
    s = simple_single_vehicle(rng, sid)
    s.template = "fraud_certificate_mismatch"
    s.documents = [("attestation", f"attestation:{sid}".encode())]
    s.certificate = CertificateReading(
        is_certificate=True, policy_number="CI-AUTO-0099", vehicle_plate="5555XY01"
    )
    s.expected_category = "potential_fraud"
    return s


def fraud_duplicate_photo(rng: random.Random, sid: str, reused: bytes) -> Scenario:
    s = simple_single_vehicle(rng, sid)
    s.template = "fraud_duplicate_photo"
    s.photos = [reused]
    s.damage = _damage(
        rng, areas=["front"], low=80000, high=300000, consistent=False
    )  # même photo, autre récit
    s.expected_category = "potential_fraud"
    return s


TEMPLATES = [
    (simple_single_vehicle, 18),
    (simple_glass, 8),
    (simple_with_constat, 10),
    (third_party_no_report, 10),
    (injury, 10),
    (rc_only_with_third_party, 8),
    (rc_only_single_vehicle, 6),
    (expired_policy, 5),
    (theft, 6),
    (high_amount, 6),
    (low_confidence, 4),
    (fraud_recent_inconsistent, 5),
    (fraud_certificate_mismatch, 4),
]
DUPLICATE_SHARE = 0.03  # part de scénarios « photo déjà utilisée »


def generate(n: int = 150, seed: int = 7) -> list[Scenario]:
    rng = random.Random(seed)  # noqa: S311 - données de test reproductibles
    makers = [maker for maker, w in TEMPLATES for _ in range(w)]
    scenarios: list[Scenario] = []
    for i in range(n):
        sid = f"S{i:03d}"
        earlier_photos = [s.photos[0] for s in scenarios if s.photos]
        if earlier_photos and rng.random() < DUPLICATE_SHARE:
            scenarios.append(fraud_duplicate_photo(rng, sid, rng.choice(earlier_photos)))
            continue
        scenarios.append(rng.choice(makers)(rng, sid))
    return scenarios
