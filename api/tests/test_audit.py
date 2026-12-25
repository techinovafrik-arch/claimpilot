import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from claimpilot.audit import (
    GENESIS_HASH,
    AuditImmutableError,
    append_event,
    mask_phone,
    verify_chain,
)
from claimpilot.models import AuditEvent


def _seed(session: Session, n: int = 3) -> list[AuditEvent]:
    events = [
        append_event(session, actor="agent", action=f"test.{i}", payload={"i": i, "txt": "é"})
        for i in range(n)
    ]
    session.commit()
    return events


def test_chain_links_and_verifies(session: Session) -> None:
    events = _seed(session)
    assert events[0].prev_hash == GENESIS_HASH
    assert events[1].prev_hash == events[0].hash
    assert events[2].prev_hash == events[1].hash
    result = verify_chain(session)
    assert result.valid and result.count == 3


def test_empty_chain_is_valid(session: Session) -> None:
    result = verify_chain(session)
    assert result.valid and result.count == 0


def test_tampering_is_detected(session: Session) -> None:
    events = _seed(session)
    # Modification directe en SQL (contourne l'ORM), comme le ferait un attaquant.
    session.execute(
        text("UPDATE audit_events SET action = 'falsifie' WHERE seq = :s"), {"s": events[1].seq}
    )
    session.commit()
    session.expire_all()
    result = verify_chain(session)
    assert not result.valid
    assert result.first_broken_seq == events[1].seq


def test_deletion_is_detected(session: Session) -> None:
    events = _seed(session)
    session.execute(text("DELETE FROM audit_events WHERE seq = :s"), {"s": events[0].seq})
    session.commit()
    session.expire_all()
    assert not verify_chain(session).valid


def test_orm_update_refused(session: Session) -> None:
    _seed(session, 1)
    evt = session.scalars(select(AuditEvent)).one()
    evt.action = "modifie"
    with pytest.raises(AuditImmutableError):
        session.flush()


def test_orm_delete_refused(session: Session) -> None:
    _seed(session, 1)
    evt = session.scalars(select(AuditEvent)).one()
    session.delete(evt)
    with pytest.raises(AuditImmutableError):
        session.flush()


def test_mask_phone() -> None:
    assert mask_phone("+2250700000001") == "*" * 11 + "01"
    assert mask_phone("7") == "*"
