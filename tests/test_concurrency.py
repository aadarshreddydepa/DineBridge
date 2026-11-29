"""Two phones placing the first order at one table at the same instant must share one visit."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections

from api import services, staff
from api.db import all_rows, execute, one
from tests.factory import make_restaurant, set_ctx


@pytest.mark.concurrency
@pytest.mark.django_db(transaction=True)
def test_concurrent_first_orders_share_one_visit():
    # Rows are really committed here, so use a slug no other test uses.
    r = make_restaurant(f"race-{uuid.uuid4().hex[:8]}")
    for index in (1, 2):
        execute("""INSERT INTO browser_access(tenant_id, outlet_id, table_id, expected_visit_number,
                                              token_hash, expires_at)
                   VALUES (%s, %s, %s, 1, sha256(%s::bytea), now() + interval '12 hours')""",
                [r.tenant_id, r.outlet_id, r.table_id, f"{r.qr_raw}-{index}".encode()])
    accesses = all_rows("""SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                                  expires_at, revoked_at FROM browser_access WHERE table_id = %s ORDER BY id""",
                        [r.table_id])
    payload = {"lines": [{"offering_id": r.offering_id, "quantity": 1, "expected_version": 1,
                          "expected_price_paise": 29900, "option_ids": [], "notes": ""}]}
    barrier = Barrier(2)

    def submit(index):
        try:
            set_ctx(r.tenant_id)  # each thread has its own connection, so its own (guest) context
            barrier.wait()
            return services.place_order(accesses[index], payload, f"race-order-{index}")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (0, 1)))
    assert all(created for _, created in results)

    set_ctx(r.tenant_id, r.owner_id)
    visits = all_rows("SELECT id FROM dining_visit WHERE table_id = %s", [r.table_id])
    assert len(visits) == 1, visits
    visit_id = visits[0]["id"]
    assert one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit_id])["n"] == 2
    staff.start_checkout(visit_id, r.owner_id)
    for line in all_rows("SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s",
                         [visit_id]):
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(line["id"], r.owner_id, state, 1, revision, "")
    billing = {"external_bill_ref": "RACE-1", "external_total_paise": 59800, "payment_method_label": "cash"}
    closure, created = staff.complete_billing(visit_id, r.owner_id, billing)
    repeated, created_again = staff.complete_billing(visit_id, r.owner_id, billing)
    assert created and not created_again and closure["id"] == repeated["id"]
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [r.table_id])["next_visit_number"] == 2
