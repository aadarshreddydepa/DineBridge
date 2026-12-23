import hashlib
import secrets
import uuid

from django.conf import settings
from django.db import transaction
from psycopg.types.json import Jsonb
from rest_framework.response import Response

from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.policy import MANAGERS, staff_route
from api.serializers import (BrandUpdateInput, CategoryInput, ItemInput, QuickItemInput,
                             ModifierGroupInput, ModifierOptionInput, OutletModifierInput,
                             OfferingInput, OfferingUpdateInput,
                             OutletBrandInput, OutletOrderingInput,
                             TableInput, VariantInput)
from api import services
from api.services import append_event, audit
from api.table_qr import table_qr_token, table_qr_url


def _brand(brand_id):
    brand = one("SELECT id, tenant_id FROM brand WHERE id = %s", [brand_id])
    if not brand:
        raise DomainError("BRAND_NOT_FOUND", "Brand not found.", 404)
    return brand


def _outlet(outlet_id):
    outlet = one("SELECT id, tenant_id, brand_id FROM outlet WHERE id = %s", [outlet_id])
    if not outlet:
        raise DomainError("OUTLET_NOT_FOUND", "Outlet not found.", 404)
    return outlet


def _validate_assets(tenant_id, data):
    for field in ("logo_asset_id", "icon_asset_id", "hero_asset_id"):
        asset_id = data.get(field)
        if asset_id and not one("SELECT id FROM media_asset WHERE id = %s AND tenant_id = %s AND status = 'READY'",
                                [asset_id, tenant_id]):
            raise DomainError("INVALID_ASSET", f"{field} must be a ready asset owned by this tenant.", 422)


def _changes(data, allowed):
    fields = [field for field in allowed if field in data]
    if not fields:
        raise DomainError("EMPTY_UPDATE", "Provide at least one field to update.", 422)
    return fields


def _brand_event(brand, actor_id, event_type, entity_type, entity_id):
    outlets = all_rows("SELECT id FROM outlet WHERE brand_id = %s ORDER BY id", [brand["id"]])
    for outlet in outlets:
        execute("UPDATE outlet SET menu_version = menu_version + 1, updated_at = now() WHERE id = %s", [outlet["id"]])
        audit(brand["tenant_id"], outlet["id"], actor_id, event_type, entity_type, entity_id)
        append_event(brand["tenant_id"], outlet["id"], event_type,
                     {"entity_type": entity_type, "entity_id": str(entity_id)})


@staff_route(["PATCH"], entity="brand", roles=MANAGERS, scope="tenant")
def brand_update(request, principal, target, brand_id):
    brand = _brand(brand_id)
    serializer = BrandUpdateInput(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("display_name", "short_name", "primary_color", "accent_color",
                             "support_email", "support_phone", "logo_asset_id", "icon_asset_id", "hero_asset_id"))
    _validate_assets(brand["tenant_id"], data)
    with transaction.atomic():
        one("SELECT id FROM brand WHERE id = %s FOR UPDATE", [brand_id])
        assignments = ", ".join(f"{field} = %s" for field in fields)
        updated = one(f"UPDATE brand SET {assignments}, updated_at = now() WHERE id = %s RETURNING *",
                      [*(data[field] for field in fields), brand_id])
        _brand_event(brand, principal.id, "brand.updated", "brand", brand_id)
    return Response(updated)


@staff_route(["PATCH"], entity="outlet", roles=MANAGERS)
def outlet_brand_update(request, principal, target, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = OutletBrandInput(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("display_name", "primary_color", "accent_color", "support_email",
                             "support_phone", "logo_asset_id", "icon_asset_id", "hero_asset_id"))
    _validate_assets(outlet["tenant_id"], data)
    with transaction.atomic():
        one("SELECT id FROM outlet WHERE id = %s FOR UPDATE", [outlet_id])
        execute("""INSERT INTO outlet_brand_override(tenant_id, outlet_id)
                   VALUES (%s, %s) ON CONFLICT (outlet_id) DO NOTHING""",
                [outlet["tenant_id"], outlet_id])
        assignments = ", ".join(f"{field} = %s" for field in fields)
        updated = one(f"""UPDATE outlet_brand_override SET {assignments}, updated_at = now()
                          WHERE outlet_id = %s RETURNING *""",
                      [*(data[field] for field in fields), outlet_id])
        audit(outlet["tenant_id"], outlet_id, principal.id, "outlet.brand_updated", "outlet", outlet_id)
        append_event(outlet["tenant_id"], outlet_id, "outlet.brand_updated", {"outlet_id": str(outlet_id)})
    return Response(updated)


@staff_route(["PATCH"], entity="outlet", roles=MANAGERS)
def outlet_ordering_update(request, principal, target, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = OutletOrderingInput(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("ordering_enabled", "delay_message", "kitchen_parallelism", "avg_unit_minutes",
                             "visit_gate"))
    with transaction.atomic():
        assignments = ", ".join(f"{field} = %s" for field in fields)
        updated = one(f"""UPDATE outlet SET {assignments}, menu_version = menu_version + 1,
                         updated_at = now() WHERE id = %s RETURNING id, ordering_enabled,
                         delay_message, menu_version, kitchen_parallelism, avg_unit_minutes, visit_gate""",
                      [*(data[field] for field in fields), outlet_id])
        if data.get("ordering_enabled"):
            services.ordering_settings(outlet_id)
        audit(outlet["tenant_id"], outlet_id, principal.id, "outlet.ordering_updated", "outlet", outlet_id)
        append_event(outlet["tenant_id"], outlet_id, "outlet.ordering_updated", {"outlet_id": str(outlet_id)})
    return Response(updated)


@staff_route(["POST"], entity="brand", roles=MANAGERS, scope="tenant")
def category_create(request, principal, target, brand_id):
    brand = _brand(brand_id)
    serializer = CategoryInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    with transaction.atomic():
        created = one("""INSERT INTO menu_category(tenant_id, brand_id, name, display_order)
                         VALUES (%s, %s, %s, %s) RETURNING id, name, display_order""",
                      [brand["tenant_id"], brand_id, data["name"], data["display_order"]])
        _brand_event(brand, principal.id, "catalogue.category_created", "menu_category", created["id"])
    return Response(created, status=201)


@staff_route(["POST"], entity="brand", roles=MANAGERS, scope="tenant")
def item_create(request, principal, target, brand_id):
    brand = _brand(brand_id)
    serializer = ItemInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if not one("SELECT id FROM menu_category WHERE id = %s AND brand_id = %s AND active",
               [data["category_id"], brand_id]):
        raise DomainError("INVALID_CATEGORY", "Category does not belong to this brand.", 422)
    with transaction.atomic():
        created = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name,
                                               description, dietary_type, allergens)
                         VALUES (%s, %s, %s, %s, %s, %s, %s)
                         RETURNING id, name, dietary_type""",
                      [brand["tenant_id"], brand_id, data["category_id"], data["name"],
                       data["description"], data["dietary_type"], Jsonb(data["allergens"])])
        _brand_event(brand, principal.id, "catalogue.item_created", "menu_item", created["id"])
    return Response(created, status=201)


@staff_route(["POST"], entity="outlet", roles=MANAGERS, scope="tenant")
def quick_item_create(request, principal, target, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = QuickItemInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if not one("SELECT id FROM menu_category WHERE id = %s AND brand_id = %s AND active",
               [data["category_id"], outlet["brand_id"]]):
        raise DomainError("INVALID_CATEGORY", "Category does not belong to this outlet's brand.", 422)
    with transaction.atomic():
        item = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name,
                                              description, dietary_type, allergens)
                      VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, name""",
                   [outlet["tenant_id"], outlet["brand_id"], data["category_id"], data["name"],
                    data["description"], data["dietary_type"], Jsonb(data["allergens"])])
        variant = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
                         VALUES (%s, %s, %s, 'Regular') RETURNING id""",
                      [outlet["tenant_id"], outlet["brand_id"], item["id"]])
        offering = one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id,
                                                      price_paise, estimate_max_minutes)
                          VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, version""",
                       [outlet["tenant_id"], outlet["brand_id"], outlet_id, variant["id"],
                        data["price_paise"], data["estimate_max_minutes"]])
        _brand_event({"id": outlet["brand_id"], "tenant_id": outlet["tenant_id"]}, principal.id,
                     "catalogue.item_created", "menu_item", item["id"])
    return Response({"item": item, "variant": variant, "offering": offering}, status=201)


@staff_route(["DELETE"], entity="category", roles=MANAGERS, scope="tenant")
def category_delete(request, principal, target, category_id):
    category = one("SELECT id, tenant_id, brand_id FROM menu_category WHERE id = %s AND active", [category_id])
    if not category:
        raise DomainError("CATEGORY_NOT_FOUND", "Category not found.", 404)
    with transaction.atomic():
        one("SELECT id FROM menu_category WHERE id = %s FOR UPDATE", [category_id])
        if one("SELECT id FROM menu_item WHERE category_id = %s AND active LIMIT 1", [category_id]):
            raise DomainError("CATEGORY_NOT_EMPTY", "Remove or move its dishes before deleting this category.", 409)
        execute("UPDATE menu_category SET active = false, updated_at = now() WHERE id = %s", [category_id])
        _brand_event({"id": category["brand_id"], "tenant_id": category["tenant_id"]}, principal.id,
                     "catalogue.category_removed", "menu_category", category_id)
    return Response({"deleted": True, "category_id": category_id})


@staff_route(["PATCH", "DELETE"], entity="item", roles=MANAGERS, scope="tenant")
def item_manage(request, principal, target, item_id):
    item = one("SELECT id, tenant_id, brand_id, tax_category_id FROM menu_item WHERE id = %s AND active", [item_id])
    if not item:
        raise DomainError("ITEM_NOT_FOUND", "Menu item not found.", 404)
    if request.method == "DELETE":
        with transaction.atomic():
            one("SELECT id FROM menu_item WHERE id = %s FOR UPDATE", [item_id])
            execute("UPDATE menu_item SET active = false, updated_at = now() WHERE id = %s", [item_id])
            _brand_event({"id": item["brand_id"], "tenant_id": item["tenant_id"]}, principal.id,
                         "catalogue.item_removed", "menu_item", item_id)
        return Response({"deleted": True, "item_id": item_id})
    serializer = ItemInput(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("category_id", "name", "description", "dietary_type", "allergens", "tax_category_id"))
    if "category_id" in data and not one(
        "SELECT id FROM menu_category WHERE id = %s AND brand_id = %s AND active",
        [data["category_id"], item["brand_id"]],
    ):
        raise DomainError("INVALID_CATEGORY", "Category does not belong to this restaurant.", 422)
    # An explicit tax category applies at every outlet of the brand; null means each outlet's default.
    if data.get("tax_category_id") and not one(
        "SELECT id FROM tax_category WHERE id = %s AND tenant_id = %s AND active",
        [data["tax_category_id"], item["tenant_id"]],
    ):
        raise DomainError("INVALID_TAX_CATEGORY", "Choose an active tax category of this restaurant.", 422)
    with transaction.atomic():
        one("SELECT id FROM menu_item WHERE id = %s FOR UPDATE", [item_id])
        assignments = ", ".join(f"{field} = %s" for field in fields)
        values = [Jsonb(data[field]) if field == "allergens" else data[field] for field in fields]
        updated = one(f"UPDATE menu_item SET {assignments}, updated_at = now() WHERE id = %s "
                      "RETURNING id, category_id, name, description, dietary_type, tax_category_id", [*values, item_id])
        if "tax_category_id" in data and data["tax_category_id"] != item["tax_category_id"]:
            audit(item["tenant_id"], None, principal.id, "item.tax_category_changed", "menu_item", item_id,
                  before={"tax_category_id": str(item["tax_category_id"]) if item["tax_category_id"] else None},
                  after={"tax_category_id": str(data["tax_category_id"]) if data["tax_category_id"] else None})
        _brand_event({"id": item["brand_id"], "tenant_id": item["tenant_id"]}, principal.id,
                     "catalogue.item_updated", "menu_item", item_id)
    return Response(updated)


@staff_route(["POST"], entity="item", roles=MANAGERS, scope="tenant")
def variant_create(request, principal, target, item_id):
    item = one("SELECT id, tenant_id, brand_id FROM menu_item WHERE id = %s AND active", [item_id])
    if not item:
        raise DomainError("ITEM_NOT_FOUND", "Menu item not found.", 404)
    serializer = VariantInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    with transaction.atomic():
        created = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name, display_order)
                         VALUES (%s, %s, %s, %s, %s) RETURNING id, name, display_order""",
                      [item["tenant_id"], item["brand_id"], item_id, data["name"], data["display_order"]])
        _brand_event({"id": item["brand_id"], "tenant_id": item["tenant_id"]}, principal.id,
                     "catalogue.variant_created", "item_variant", created["id"])
    return Response(created, status=201)


@staff_route(["POST"], entity="variant", roles=MANAGERS, scope="tenant")
def modifier_group_create(request, principal, target, variant_id):
    variant = one("SELECT id, tenant_id, brand_id FROM item_variant WHERE id = %s AND active", [variant_id])
    if not variant:
        raise DomainError("VARIANT_NOT_FOUND", "Variant not found.", 404)
    serializer = ModifierGroupInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    with transaction.atomic():
        created = one("""INSERT INTO modifier_group(tenant_id, brand_id, variant_id,
                                                    name, min_choices, max_choices, display_order)
                         VALUES (%s, %s, %s, %s, %s, %s, %s)
                         RETURNING id, name, min_choices, max_choices, display_order""",
                      [variant["tenant_id"], variant["brand_id"], variant_id, data["name"],
                       data["min_choices"], data["max_choices"], data["display_order"]])
        _brand_event({"id": variant["brand_id"], "tenant_id": variant["tenant_id"]}, principal.id,
                     "catalogue.modifier_group_created", "modifier_group", created["id"])
    return Response(created, status=201)


@staff_route(["POST"], entity="group", roles=MANAGERS, scope="tenant")
def modifier_option_create(request, principal, target, group_id):
    group = one("SELECT id, tenant_id, brand_id FROM modifier_group WHERE id = %s AND active", [group_id])
    if not group:
        raise DomainError("GROUP_NOT_FOUND", "Modifier group not found.", 404)
    serializer = ModifierOptionInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    with transaction.atomic():
        created = one("""INSERT INTO modifier_option(tenant_id, brand_id, group_id, name)
                         VALUES (%s, %s, %s, %s) RETURNING id, name""",
                      [group["tenant_id"], group["brand_id"], group_id, serializer.validated_data["name"]])
        _brand_event({"id": group["brand_id"], "tenant_id": group["tenant_id"]}, principal.id,
                     "catalogue.modifier_option_created", "modifier_option", created["id"])
    return Response(created, status=201)


@staff_route(["POST"], entity="outlet", roles=MANAGERS)
def outlet_modifier_create(request, principal, target, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = OutletModifierInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if not one("SELECT id FROM modifier_option WHERE id = %s AND tenant_id = %s AND brand_id = %s AND active",
               [data["option_id"], outlet["tenant_id"], outlet["brand_id"]]):
        raise DomainError("INVALID_OPTION", "Option does not belong to this outlet's brand.", 422)
    with transaction.atomic():
        created = one("""INSERT INTO outlet_modifier(tenant_id, brand_id, outlet_id,
                                                     option_id, price_delta_paise, available)
                         VALUES (%s, %s, %s, %s, %s, %s)
                         RETURNING id, option_id, price_delta_paise, available, version""",
                      [outlet["tenant_id"], outlet["brand_id"], outlet_id, data["option_id"],
                       data["price_delta_paise"], data["available"]])
        execute("UPDATE outlet SET menu_version = menu_version + 1 WHERE id = %s", [outlet_id])
        audit(outlet["tenant_id"], outlet_id, principal.id, "outlet_modifier.created", "outlet_modifier", created["id"])
        append_event(outlet["tenant_id"], outlet_id, "outlet_modifier.created",
                     {"outlet_modifier_id": str(created["id"])})
    return Response(created, status=201)


@staff_route(["POST"], entity="outlet", roles=MANAGERS)
def offering_create(request, principal, target, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = OfferingInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if not one("SELECT id FROM item_variant WHERE id = %s AND tenant_id = %s AND brand_id = %s AND active",
               [data["variant_id"], outlet["tenant_id"], outlet["brand_id"]]):
        raise DomainError("INVALID_VARIANT", "Variant does not belong to this outlet's brand.", 422)
    with transaction.atomic():
        created = one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id,
                                                     price_paise, estimate_min_minutes,
                                                     estimate_max_minutes, available)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                         RETURNING id, variant_id, price_paise, available, version""",
                      [outlet["tenant_id"], outlet["brand_id"], outlet_id, data["variant_id"],
                       data["price_paise"], data["estimate_min_minutes"],
                       data["estimate_max_minutes"], data["available"]])
        execute("UPDATE outlet SET menu_version = menu_version + 1 WHERE id = %s", [outlet_id])
        audit(outlet["tenant_id"], outlet_id, principal.id, "offering.created", "outlet_offering", created["id"])
        append_event(outlet["tenant_id"], outlet_id, "offering.created", {"offering_id": str(created["id"])})
    return Response(created, status=201)


@staff_route(["PATCH"], entity="outlet", roles=MANAGERS)
def offering_update(request, principal, target, outlet_id, offering_id):
    outlet = _outlet(outlet_id)
    serializer = OfferingUpdateInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("price_paise", "estimate_min_minutes", "estimate_max_minutes", "available", "active"))
    with transaction.atomic():
        one("SELECT id FROM outlet WHERE id = %s FOR UPDATE", [outlet_id])
        offering = one("SELECT * FROM outlet_offering WHERE id = %s AND outlet_id = %s FOR UPDATE", [offering_id, outlet_id])
        if not offering:
            raise DomainError("OFFERING_NOT_FOUND", "Offering not found.", 404)
        if offering["version"] != data["expected_version"]:
            raise DomainError("REVISION_CONFLICT", "Refresh the offering before editing.", 409,
                              {"version": offering["version"]})
        lower = data.get("estimate_min_minutes", offering["estimate_min_minutes"])
        upper = data.get("estimate_max_minutes", offering["estimate_max_minutes"])
        if upper < lower:
            raise DomainError("INVALID_ESTIMATE", "Maximum estimate must be at least the minimum.", 422)
        assignments = ", ".join(f"{field} = %s" for field in fields)
        updated = one(f"""UPDATE outlet_offering SET {assignments}, version = version + 1,
                         updated_at = now() WHERE id = %s
                         RETURNING id, price_paise, available, active, estimate_min_minutes,
                                   estimate_max_minutes, version""",
                      [*(data[field] for field in fields), offering_id])
        execute("UPDATE outlet SET menu_version = menu_version + 1 WHERE id = %s", [outlet_id])
        audit(outlet["tenant_id"], outlet_id, principal.id, "offering.updated", "outlet_offering", offering_id,
              before={"version": offering["version"]}, after={"version": updated["version"]})
        append_event(outlet["tenant_id"], outlet_id, "offering.updated", {"offering_id": str(offering_id)})
    return Response(updated)


def create_table(request, principal, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = TableInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    table_id = uuid.uuid4()
    nonce = secrets.token_bytes(32)
    raw = table_qr_token(table_id, nonce)
    with transaction.atomic():
        created = one("""INSERT INTO dining_table(id, tenant_id, outlet_id, label, seating_capacity, qr_token_hash, qr_nonce)
                         VALUES (%s, %s, %s, %s, %s, %s, %s)
                         ON CONFLICT (outlet_id, label) WHERE active DO NOTHING
                         RETURNING id, label, seating_capacity""",
                      [table_id, outlet["tenant_id"], outlet_id, serializer.validated_data["label"],
                       serializer.validated_data["seating_capacity"], hashlib.sha256(raw.encode()).digest(), nonce])
        if created is None:
            raise DomainError("TABLE_NAME_TAKEN", "This table name is already in use. Choose another name.", 409)
        audit(outlet["tenant_id"], outlet_id, principal.id, "table.created", "dining_table", created["id"])
    return Response({**created, "qr_url": table_qr_url(request, raw)}, status=201)


@staff_route(["GET"], entity="table", roles=MANAGERS)
def table_current_qr(request, principal, target, table_id):
    target = one("SELECT id, outlet_id, label, qr_nonce FROM dining_table WHERE id = %s AND active", [table_id])
    if not target:
        raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
    if target["qr_nonce"] is None:
        raise DomainError("QR_NOT_RETRIEVABLE", "This table was created before QR viewing was available. Regenerate its QR once, then print the replacement.", 409)
    raw = table_qr_token(target["id"], target["qr_nonce"])
    return Response({"table_id": table_id, "label": target["label"], "qr_url": table_qr_url(request, raw)})


@staff_route(["POST"], entity="table", roles=MANAGERS)
def table_rotate_qr(request, principal, target, table_id):
    target = one("SELECT id, tenant_id, outlet_id FROM dining_table WHERE id = %s AND active", [table_id])
    if not target:
        raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
    nonce = secrets.token_bytes(32)
    raw = table_qr_token(table_id, nonce)
    with transaction.atomic():
        one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [table_id])
        execute("UPDATE dining_table SET qr_token_hash = %s, qr_nonce = %s, qr_rotated_at = now(), updated_at = now() WHERE id = %s",
                [hashlib.sha256(raw.encode()).digest(), nonce, table_id])
        execute("UPDATE browser_access SET revoked_at = now() WHERE table_id = %s AND revoked_at IS NULL", [table_id])
        audit(target["tenant_id"], target["outlet_id"], principal.id, "table.qr_rotated", "dining_table", table_id)
        append_event(target["tenant_id"], target["outlet_id"], "table.qr_rotated", {"table_id": str(table_id)})
    return Response({"table_id": table_id, "qr_url": table_qr_url(request, raw)})


@staff_route(["DELETE"], entity="table", roles=MANAGERS)
def table_delete(request, principal, target, table_id):
    target = one("SELECT id, tenant_id, outlet_id FROM dining_table WHERE id = %s AND active", [table_id])
    if not target:
        raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
    with transaction.atomic():
        one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [table_id])
        active_visit = services.active_visit(table_id)
        if active_visit:
            raise DomainError("TABLE_IN_USE", "Finish the active visit before removing this table.", 409)
        execute("UPDATE dining_table SET active = false, updated_at = now() WHERE id = %s", [table_id])
        execute("UPDATE browser_access SET revoked_at = now() WHERE table_id = %s AND revoked_at IS NULL", [table_id])
        audit(target["tenant_id"], target["outlet_id"], principal.id, "table.removed", "dining_table", table_id)
        append_event(target["tenant_id"], target["outlet_id"], "table.removed", {"table_id": str(table_id)})
    return Response({"deleted": True, "table_id": table_id})
