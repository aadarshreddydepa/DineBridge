"""End-to-end flow: scan, order, staff operations, billing. Ported from db/tests/smoke_api.py."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch as mock_patch
from urllib.parse import urlsplit

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.utils import override_settings
from PIL import Image
from pillow_heif import register_heif_opener

from django.test import Client

from api import staff
from api.db import one
from tests.factory import login, make_outlet_row, make_staff, patch, post, scan_and_order, set_ctx


def test_scan_order_serve_bill(client, alpha):
    r = alpha
    tenant, brand, outlet = {"id": r.tenant_id}, {"id": r.brand_id}, {"id": r.outlet_id}
    category, item, variant = {"id": r.category_id}, {"id": r.item_id}, {"id": r.variant_id}
    offering, table, qr_raw = {"id": r.offering_id}, {"id": r.table_id}, r.qr_raw
    set_ctx(r.tenant_id)
    other_outlet = {"id": make_outlet_row(r.tenant_id, r.brand_id, "two")}
    assert client.get("/healthz").status_code == 200
    config = client.get(f"/api/v1/outlets/{outlet['id']}/config")
    assert config.status_code == 200 and config.json()["display_name"] == "Smoke Kitchen", config.content
    menu = client.get(f"/api/v1/outlets/{outlet['id']}/menu")
    assert menu.status_code == 200 and len(menu.json()["categories"]) == 1, menu.content
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    qr = client.get(f"/q/{qr_raw}")
    assert qr.status_code == 302 and "db_access" in qr.cookies, qr.content
    access = client.get("/api/v1/access")
    assert access.status_code == 200 and access.json()["table_label"] == "T1", access.content
    assert access.json()["visit_id"] is None
    assert str(access.json()["outlet_id"]) == str(outlet["id"]), access.content
    set_ctx(r.tenant_id)
    assert one("SELECT count(*) AS n FROM dining_visit WHERE table_id = %s", [table["id"]])["n"] == 0

    order_body = {"lines": [{"offering_id": str(offering["id"]), "quantity": 2,
                             "expected_version": 1, "expected_price_paise": 29900,
                             "option_ids": [], "notes": "Mild"}]}
    mismatch = client.get("/api/v1/table?expected_access=another-scan")
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "ACCESS_CHANGED"
    assert client.get("/api/v1/table", {"expected_access": access.json()["access_id"]}).status_code == 200
    csrf_fail = client.post("/api/v1/orders", data=json.dumps(order_body), content_type="application/json",
                            HTTP_IDEMPOTENCY_KEY="smoke-order-one")
    assert csrf_fail.status_code == 403, csrf_fail.content
    order_response = post(client, "/api/v1/orders", order_body, csrf, HTTP_IDEMPOTENCY_KEY="smoke-order-one")
    assert order_response.status_code == 201, order_response.content
    order = order_response.json()
    assert order["subtotal_paise"] == 59800
    own_orders = client.get("/api/v1/orders")
    assert own_orders.status_code == 200 and len(own_orders.json()["orders"]) == 1
    retry = post(client, "/api/v1/orders", order_body, csrf, HTTP_IDEMPOTENCY_KEY="smoke-order-one")
    assert retry.status_code == 200 and retry.json()["id"] == order["id"], retry.content
    changed_payload = {"lines": [{**order_body["lines"][0], "quantity": 1}]}
    conflict = post(client, "/api/v1/orders", changed_payload, csrf, HTTP_IDEMPOTENCY_KEY="smoke-order-one")
    assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT", conflict.content
    visit_id = order["visit_id"]
    assert client.get("/api/v1/access").json()["visit_id"] == visit_id
    line_id = order["lines"][0]["id"]

    login(client, r.owner_email)
    staff_outlets = client.get("/api/v1/staff/outlets")
    assert staff_outlets.status_code == 200 and len(staff_outlets.json()["outlets"]) == 2, staff_outlets.content
    assert staff_outlets.json()["outlets"][0]["can_edit_brand"] is True
    staff_catalogue = client.get(f"/api/v1/staff/outlets/{outlet['id']}/catalogue")
    assert staff_catalogue.status_code == 200 and len(staff_catalogue.json()["items"]) == 1, staff_catalogue.content
    quick_item = post(client, f"/api/v1/staff/outlets/{outlet['id']}/quick-items",
                      {"category_id": str(category["id"]), "name": "Fresh Lime Soda",
                       "dietary_type": "VEGAN", "price_paise": 9900,
                       "estimate_max_minutes": 10}, csrf)
    assert quick_item.status_code == 201, quick_item.content
    set_ctx(r.tenant_id)
    assert one("SELECT count(*) AS n FROM outlet_offering WHERE outlet_id = %s", [outlet["id"]])["n"] == 2
    public_menu = client.get(f"/api/v1/outlets/{outlet['id']}/menu").json()
    assert any(dish["name"] == "Fresh Lime Soda" for section in public_menu["categories"] for dish in section["items"])
    other_menu = client.get(f"/api/v1/outlets/{other_outlet['id']}/menu").json()
    assert not any(section["items"] for section in other_menu["categories"]), other_menu
    new_category = post(client, f"/api/v1/staff/brands/{brand['id']}/categories", {"name": "Desserts"}, csrf)
    assert new_category.status_code == 201, new_category.content
    refreshed_staff = client.get(f"/api/v1/staff/outlets/{outlet['id']}/catalogue")
    assert refreshed_staff.status_code == 200, refreshed_staff.content
    assert any(row["category_name"] == "Desserts" for row in refreshed_staff.json()["items"])
    removed_category = client.delete(f"/api/v1/staff/categories/{new_category.json()['id']}", HTTP_X_CSRFTOKEN=csrf)
    assert removed_category.status_code == 200, removed_category.content
    assert not any(row["category_name"] == "Desserts" for row in client.get(
        f"/api/v1/staff/outlets/{outlet['id']}/catalogue").json()["items"])
    with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=Path(media_dir)):
        register_heif_opener(thumbnails=False)
        image_buffer = io.BytesIO()
        Image.new("RGB", (24, 24), "#61a98c").save(image_buffer, format="PNG")
        image_bytes = image_buffer.getvalue()
        image_path = f"/api/v1/staff/items/{quick_item.json()['item']['id']}/images"
        uploaded = client.post(image_path, {
            "images": [SimpleUploadedFile("front.png", image_bytes, content_type="image/png"),
                       SimpleUploadedFile("side.png", image_bytes, content_type="image/png")]
        }, HTTP_X_CSRFTOKEN=csrf)
        assert uploaded.status_code == 201 and len(uploaded.json()["images"]) == 2, uploaded.content
        photo_catalogue = client.get(f"/api/v1/staff/outlets/{outlet['id']}/catalogue")
        assert photo_catalogue.status_code == 200, photo_catalogue.content
        photo_row = next(row for row in photo_catalogue.json()["items"] if row["item_name"] == "Fresh Lime Soda")
        assert photo_row["primary_image_url"] == uploaded.json()["images"][0]["url"]
        public_menu = client.get(f"/api/v1/outlets/{outlet['id']}/menu").json()
        quick_dish = next(dish for section in public_menu["categories"] for dish in section["items"]
                          if dish["name"] == "Fresh Lime Soda")
        assert len(quick_dish["image_urls"]) == 2 and quick_dish["image_url"].startswith("/uploads/")
        removed = client.delete(f"{image_path}/{uploaded.json()['images'][0]['id']}", HTTP_X_CSRFTOKEN=csrf)
        assert removed.status_code == 200 and len(removed.json()["images"]) == 1, removed.content
        heic_buffer = io.BytesIO()
        Image.new("RGB", (24, 24), "#61a98c").save(heic_buffer, format="HEIF")
        heic_upload = client.post(image_path, {
            "images": [SimpleUploadedFile("phone.heic", heic_buffer.getvalue(), content_type="image/heic")]
        }, HTTP_X_CSRFTOKEN=csrf)
        assert heic_upload.status_code == 201 and len(heic_upload.json()["images"]) == 2, heic_upload.content
    volume_file = None
    try:
        real_upload = client.post(image_path, {
            "images": [SimpleUploadedFile("volume.png", image_bytes, content_type="image/png")]
        }, HTTP_X_CSRFTOKEN=csrf)
        assert real_upload.status_code == 201, real_upload.content
        volume_url = real_upload.json()["images"][-1]["url"]
        volume_file = settings.MEDIA_ROOT / volume_url.removeprefix("/uploads/")
        assert volume_file.is_file() and volume_file.stat().st_size > 0
        served = client.get(volume_url)
        assert served.status_code == 200 and served["Content-Type"] == "image/webp"
    finally:
        if volume_file:
            volume_file.unlink(missing_ok=True)
    with override_settings(OLLAMA_MODEL="", GROQ_API_KEY=""):
        no_ai = post(client, f"/api/v1/staff/outlets/{outlet['id']}/description-draft",
                     {"title": "Fresh Lime Soda", "draft": "Lime and soda"}, csrf)
        assert no_ai.status_code == 503 and no_ai.json()["code"] == "AI_NOT_CONFIGURED", no_ai.content
    fake_ai = {"choices": [{"message": {"content": "Fresh lime soda with a bright citrus finish."}}]}
    with override_settings(OLLAMA_MODEL="", GROQ_API_KEY="test"), mock_patch("api.ai_views.urlopen", return_value=io.BytesIO(json.dumps(fake_ai).encode())):
        drafted = post(client, f"/api/v1/staff/outlets/{outlet['id']}/description-draft",
                       {"title": "Fresh Lime Soda", "draft": "Lime and soda"}, csrf)
        assert drafted.status_code == 200 and drafted.json()["description"].startswith("Fresh lime"), drafted.content
    new_table = post(client, f"/api/v1/staff/outlets/{outlet['id']}/tables",
                     {"label": "T2", "seating_capacity": 6}, csrf)
    assert new_table.status_code == 201 and "/q/" in new_table.json()["qr_url"], new_table.content
    assert new_table.json()["seating_capacity"] == 6
    duplicate = post(client, f"/api/v1/staff/outlets/{outlet['id']}/tables",
                     {"label": "T2", "seating_capacity": 4}, csrf)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "TABLE_NAME_TAKEN"
    current_qr = client.get(f"/api/v1/staff/tables/{new_table.json()['id']}/qr")
    assert current_qr.status_code == 200 and current_qr.json()["qr_url"] == new_table.json()["qr_url"], current_qr.content
    new_qr_path = urlsplit(new_table.json()["qr_url"]).path
    assert client.get(new_qr_path).status_code == 302
    assert any(row["label"] == "T2" and row["seating_capacity"] == 6 for row in client.get(
        f"/api/v1/staff/outlets/{outlet['id']}/tables").json()["tables"])
    removed_table = client.delete(f"/api/v1/staff/tables/{new_table.json()['id']}", HTTP_X_CSRFTOKEN=csrf)
    assert removed_table.status_code == 200, removed_table.content
    assert client.get(new_qr_path).status_code == 404
    assert client.get(f"/q/{qr_raw}").status_code == 302
    assert not any(row["label"] == "T2" for row in client.get(
        f"/api/v1/staff/outlets/{outlet['id']}/tables").json()["tables"])
    replacement = post(client, f"/api/v1/staff/outlets/{outlet['id']}/tables",
                       {"label": "T2", "seating_capacity": 4}, csrf)
    assert replacement.status_code == 201 and replacement.json()["id"] != new_table.json()["id"]
    assert client.get(new_qr_path).status_code == 404
    group = post(client, f"/api/v1/staff/variants/{variant['id']}/modifier-groups",
                 {"name": "Extras", "min_choices": 0, "max_choices": 1}, csrf)
    assert group.status_code == 201, group.content
    option = post(client, f"/api/v1/staff/modifier-groups/{group.json()['id']}/options",
                  {"name": "Raita"}, csrf)
    assert option.status_code == 201, option.content
    outlet_modifier = post(client, f"/api/v1/staff/outlets/{outlet['id']}/modifiers",
                           {"option_id": option.json()["id"], "price_delta_paise": 2500}, csrf)
    assert outlet_modifier.status_code == 201, outlet_modifier.content
    refreshed_menu = client.get(f"/api/v1/outlets/{outlet['id']}/menu").json()
    assert refreshed_menu["categories"][0]["items"][0]["variants"][0]["modifier_groups"][0]["options"][0]["name"] == "Raita"
    brand_update = patch(client, f"/api/v1/staff/brands/{brand['id']}",
                         {"display_name": "Smoke Kitchen Updated"}, csrf)
    assert brand_update.status_code == 200, brand_update.content
    override = patch(client, f"/api/v1/staff/outlets/{outlet['id']}/branding",
                     {"display_name": "Smoke at One"}, csrf)
    assert override.status_code == 200, override.content
    assert client.get(f"/api/v1/outlets/{outlet['id']}/config").json()["display_name"] == "Smoke at One"
    tables = client.get(f"/api/v1/staff/outlets/{outlet['id']}/tables")
    assert tables.status_code == 200 and sum(t["unseen_orders"] for t in tables.json()["tables"]) == 1, tables.content
    queue = client.get(f"/api/v1/staff/outlets/{outlet['id']}/queue")
    assert queue.status_code == 200 and len(queue.json()["lines"]) == 1, queue.content
    visit_orders = client.get(f"/api/v1/staff/visits/{visit_id}/orders")
    assert visit_orders.status_code == 200 and len(visit_orders.json()["orders"]) == 1, visit_orders.content
    stream = client.get(f"/api/v1/staff/outlets/{outlet['id']}/events/stream", HTTP_ACCEPT="text/event-stream")
    assert stream.status_code == 200 and stream["Content-Type"].startswith("text/event-stream")
    checkout = post(client, f"/api/v1/staff/visits/{visit_id}/checkout", {}, csrf)
    assert checkout.status_code == 200 and checkout.json()["status"] == "CHECKOUT", checkout.content
    late_order = post(client, "/api/v1/orders", order_body, csrf, HTTP_IDEMPOTENCY_KEY="smoke-order-two")
    assert late_order.status_code == 409 and late_order.json()["code"] == "VISIT_IN_CHECKOUT", late_order.content
    billing_body = {"external_bill_ref": "POS-100", "external_total_paise": 59800,
                    "payment_method_label": "cash"}
    premature = post(client, f"/api/v1/staff/visits/{visit_id}/complete-billing", billing_body, csrf)
    assert premature.status_code == 409 and premature.json()["code"] == "VISIT_NOT_READY", premature.content

    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        changed = patch(client, f"/api/v1/staff/lines/{line_id}/progress",
                        {"to_state": state, "quantity": 2, "expected_revision": revision}, csrf)
        assert changed.status_code == 200 and changed.json()["revision"] == revision + 1, changed.content
    completed = post(client, f"/api/v1/staff/visits/{visit_id}/complete-billing", billing_body, csrf)
    assert completed.status_code == 201, completed.content
    repeated = post(client, f"/api/v1/staff/visits/{visit_id}/complete-billing", billing_body, csrf)
    assert repeated.status_code == 200 and repeated.json()["id"] == completed.json()["id"], repeated.content
    set_ctx(r.tenant_id)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [table["id"]])["next_visit_number"] == 2
    assert one("SELECT revoked_at FROM browser_access WHERE visit_id = %s", [visit_id])["revoked_at"] is not None
    events = client.get(f"/api/v1/staff/outlets/{outlet['id']}/events")
    assert events.status_code == 200 and len(events.json()["events"]) >= 5, events.content
    price_edit = patch(client, f"/api/v1/staff/outlets/{outlet['id']}/offerings/{offering['id']}",
                       {"expected_version": 1, "price_paise": 32900}, csrf)
    assert price_edit.status_code == 200 and price_edit.json()["version"] == 2, price_edit.content
    assert client.get(f"/q/{qr_raw}").status_code == 302
    stale_price = post(client, "/api/v1/orders", order_body, csrf, HTTP_IDEMPOTENCY_KEY="smoke-order-three")
    assert stale_price.status_code == 409 and stale_price.json()["code"] == "PRICE_CHANGED", stale_price.content
    rotated = post(client, f"/api/v1/staff/tables/{table['id']}/rotate-qr", {}, csrf)
    assert rotated.status_code == 200 and "/q/" in rotated.json()["qr_url"], rotated.content
    assert client.get(f"/api/v1/staff/tables/{table['id']}/qr").json()["qr_url"] == rotated.json()["qr_url"]
    assert client.get(f"/q/{qr_raw}").status_code == 404

    quick_id = quick_item.json()["item"]["id"]
    edited_item = patch(client, f"/api/v1/staff/items/{quick_id}",
                        {"name": "Citrus Soda", "description": "Fresh lime and soda."}, csrf)
    assert edited_item.status_code == 200 and edited_item.json()["name"] == "Citrus Soda", edited_item.content
    assert any(dish["name"] == "Citrus Soda" for section in client.get(
        f"/api/v1/outlets/{outlet['id']}/menu").json()["categories"] for dish in section["items"])
    removed_item = client.delete(f"/api/v1/staff/items/{quick_id}", HTTP_X_CSRFTOKEN=csrf)
    assert removed_item.status_code == 200, removed_item.content
    assert not any(dish["name"] == "Citrus Soda" for section in client.get(
        f"/api/v1/outlets/{outlet['id']}/menu").json()["categories"] for dish in section["items"])
    stream.close()


def test_progressing_a_line_marks_its_order_seen(client, alpha):
    """An order that staff are cooking has been seen, whether or not anyone pressed Acknowledge."""
    def unseen():
        tables = client.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tables").json()["tables"]
        return sum(table["unseen_orders"] for table in tables)

    def order_row():
        set_ctx(alpha.tenant_id, alpha.owner_id)
        return one("""SELECT seen_at, seen_by_id,
                             (SELECT count(*) FROM audit_event
                              WHERE action = 'order.seen' AND entity_id = o.id) AS seen_audits
                      FROM orders o WHERE id = %s""", [order["id"]])

    order = scan_and_order(Client(), alpha)
    line_id = order["lines"][0]["id"]
    kitchen_id, _ = make_staff(alpha, "KITCHEN", "kitchen@alpha.invalid")
    csrf = login(client, "kitchen@alpha.invalid")
    assert unseen() == 1 and order_row()["seen_at"] is None

    # A refused move changes nothing.
    stale = patch(client, f"/api/v1/staff/lines/{line_id}/progress",
                  {"to_state": "PREPARING", "quantity": 1, "expected_revision": 9}, csrf)
    assert stale.status_code == 409 and order_row()["seen_at"] is None

    moved = patch(client, f"/api/v1/staff/lines/{line_id}/progress",
                  {"to_state": "PREPARING", "quantity": 1, "expected_revision": 1}, csrf)
    assert moved.status_code == 200, moved.content
    first = order_row()
    assert first["seen_at"] is not None and first["seen_by_id"] == kitchen_id and first["seen_audits"] == 1
    assert unseen() == 0

    # Already seen: later moves, by anyone, leave it untouched.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(line_id, alpha.owner_id, "READY", 1, 2, "")
    staff.mark_seen(order["id"], alpha.owner_id)
    assert order_row() == first


def test_cancelling_a_line_does_not_mark_its_order_seen(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 1, 1, "Out of stock", "QUEUED")
    assert one("SELECT seen_at FROM orders WHERE id = %s", [order["id"]])["seen_at"] is None


@override_settings(OLLAMA_MODEL="llama3.2:3b", OLLAMA_BASE_URL="http://localhost:11434", GROQ_API_KEY="unused")
def test_local_draft_uses_outlet_and_scoped_category(client, raw_outlet, beta):
    alpha = raw_outlet
    csrf = login(client, alpha.owner_email)
    path = f"/api/v1/staff/outlets/{alpha.outlet_id}/description-draft"
    body = {"title": "Lime Soda", "category_id": str(beta.category_id)}
    with mock_patch("api.ai_views.urlopen") as model:
        assert post(client, path, body, csrf).status_code == 422
        model.assert_not_called()
        body["category_id"] = str(alpha.category_id)
        model.return_value = io.BytesIO(b'{"choices":[{"message":{"content":"Refreshing lime soda."}}]}')
        result = post(client, path, body, csrf)
        assert result.status_code == 200, result.content
        request = model.call_args.args[0]
        assert request.full_url == "http://localhost:11434/v1/chat/completions"
        assert not request.has_header("Authorization")
        payload = json.loads(request.data)
        context = json.loads(payload["messages"][1]["content"])
        assert context["category"] and context["outlet_hint"]
        assert context["dish"] == "Lime Soda" and context["draft"] == ""
