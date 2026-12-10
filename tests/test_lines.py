"""api/lines.py: one move of units between the buckets of an order line."""
import pytest
from django.db import transaction
from django.test import Client

from api import lines
from api.db import all_rows, one
from api.errors import DomainError
from tests.factory import scan_and_order, set_ctx


def locked(line_id):
    return one("SELECT * FROM order_line WHERE id = %s FOR UPDATE", [line_id])


def test_a_move_updates_the_buckets_and_writes_one_ledger_row_and_one_audit_row(alpha):
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with transaction.atomic():
        assert lines.apply_move(locked(line_id), alpha.owner_id, "QUEUED", "PREPARING", 1) == 2
    assert lines.buckets(locked(line_id)) == {"queued_qty": 1, "preparing_qty": 1, "ready_qty": 0,
                                              "served_qty": 0, "cancelled_qty": 0}
    ledger = all_rows("""SELECT from_state, to_state, quantity, line_revision, actor_id, reason
                         FROM line_progress_event WHERE line_id = %s""", [line_id])
    assert ledger == [{"from_state": "QUEUED", "to_state": "PREPARING", "quantity": 1, "line_revision": 2,
                       "actor_id": alpha.owner_id, "reason": None}]
    audit = one("SELECT action, before_state, after_state FROM audit_event WHERE entity_type = 'order_line'")
    assert audit == {"action": "line.progress", "before_state": {"revision": 1},
                     "after_state": {"revision": 2, "to_state": "PREPARING", "quantity": 1}}


def test_a_move_of_more_units_than_the_bucket_holds_is_refused_and_changes_nothing(alpha):
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught, transaction.atomic():
        lines.apply_move(locked(line_id), alpha.owner_id, "QUEUED", "PREPARING", 3)
    assert caught.value.code == "INVALID_PROGRESS"
    assert locked(line_id)["revision"] == 1
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE line_id = %s", [line_id])["n"] == 0


def test_ready_and_served_times_are_recorded_the_first_time_only(alpha):
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with transaction.atomic():
        lines.apply_move(locked(line_id), alpha.owner_id, "QUEUED", "PREPARING", 2)
        assert locked(line_id)["ready_at"] is None
        lines.apply_move(locked(line_id), alpha.owner_id, "PREPARING", "READY", 1)
        first = locked(line_id)
        assert first["ready_at"] is not None and first["served_at"] is None
        lines.apply_move(locked(line_id), alpha.owner_id, "READY", "SERVED", 1)
        lines.apply_move(locked(line_id), alpha.owner_id, "PREPARING", "READY", 1)
        row = locked(line_id)
    assert row["ready_at"] == first["ready_at"] and row["served_at"] is not None and row["revision"] == 5


def test_the_event_for_a_move_names_the_line_state_and_quantity():
    assert lines.progress_event("line-id", "READY", 2) == (
        "line.progress", {"line_id": "line-id", "to_state": "READY", "quantity": 2})
