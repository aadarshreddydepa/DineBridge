"""Proof that a stored bill is what was issued: a hash over its immutable content, and its figures
recomputed from its own rows. Used when a bill is issued and by `manage.py check_billing_integrity`."""
import hashlib
import json
from datetime import date, datetime, timezone
from uuid import UUID

from api.billing import tax

# Everything on a bill row except its state, the hash itself and the transaction marker.
STATE_COLUMNS = ("status", "paid_at", "voided_at", "voided_by_id", "void_reason")
UNHASHED = frozenset(STATE_COLUMNS) | {"content_hash", "created_txid"}
MONEY = ("gross_paise", "line_discount_paise", "bill_discount_paise", "net_paise", "service_charge_paise",
         "taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "round_off_paise", "total_paise")


def _canonical(value):
    """One spelling per value, whether it comes from Python or back from the database."""
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (date, UUID)):
        return str(value)
    if hasattr(value, "obj"):  # psycopg's Jsonb wrapper around a value about to be written
        return _canonical(value.obj)
    return value


def content_hash(bill, lines, groups, adjustments):
    """SHA-256 of the canonical JSON of a bill's immutable columns and all its lines, tax groups and
    adjustments. Arguments are rows as {column: value}; the order of the lists does not matter."""
    content = {
        "bill": {column: value for column, value in bill.items() if column not in UNHASHED},
        "lines": sorted(lines, key=lambda row: row["line_no"]),
        "groups": sorted(groups, key=lambda row: (row["rate_bp"], row["hsn_sac"])),
        "adjustments": sorted(adjustments, key=lambda row: str(row["id"])),
    }
    text = json.dumps(_canonical(content), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).digest()


def recomputed(bill, lines, adjustments):
    """The bill's figures computed again from its own rows, with the arithmetic of its calc_version."""
    if bill["calc_version"] != tax.CALC_VERSION:
        raise ValueError(f"no arithmetic for calc_version {bill['calc_version']}")
    key_of = {row["id"]: row["order_line_id"] for row in lines}
    return tax.compute(
        [tax.Line(row["line_no"], row["order_line_id"], row["unit_price_paise"], row["quantity"],
                  row["tax_rate_bp"], row["hsn_sac"]) for row in lines],
        [tax.Adjustment(row["kind"], key_of.get(row["bill_line_id"]), row["method"], row["value_bp"],
                        row["value_paise"], row["units"], row["id"]) for row in adjustments],
        tax.Settings(bill["prices_include_tax"], bill["round_to_rupee"]),
        tax.Seller(bill["seller_registration_type"], bill["uses_utgst"]))


def problems(loaded):
    """What is wrong with a stored bill, as a list of short strings; [] when it is sound.
    loaded: the dict service.load_bill returns."""
    bill, found = loaded["bill"], []
    if bytes(bill["content_hash"]) != content_hash(bill, loaded["lines"], loaded["groups"], loaded["adjustments"]):
        found.append("content hash does not match the stored rows")
    figures = recomputed(bill, loaded["lines"], loaded["adjustments"])
    for name in MONEY:
        if getattr(figures, name) != bill[name]:
            found.append(f"{name} differs from the recomputed figure")
    stored = {row["order_line_id"]: row for row in loaded["lines"]}
    for line in figures.lines:
        row = stored[line.key]
        if (line.gross_paise, line.line_discount_paise, line.bill_discount_share_paise, line.net_paise,
                line.complimentary_qty) != (row["gross_paise"], row["line_discount_paise"],
                                            row["bill_discount_share_paise"], row["net_paise"], row["complimentary_qty"]):
            found.append(f"line {row['line_no']} differs from the recomputed figures")
    groups = {(row["rate_bp"], row["hsn_sac"]): row for row in loaded["groups"]}
    for group in figures.groups:
        row = groups.get((group.rate_bp, group.hsn_sac))
        if not row or (group.base_paise, group.service_charge_share_paise, group.taxable_paise, group.cgst_paise,
                       group.sgst_paise, group.utgst_paise) != (
                row["base_paise"], row["service_charge_share_paise"], row["taxable_paise"], row["cgst_paise"],
                row["sgst_paise"], row["utgst_paise"]):
            found.append(f"tax group {group.rate_bp}/{group.hsn_sac} differs from the recomputed figures")
    return found
