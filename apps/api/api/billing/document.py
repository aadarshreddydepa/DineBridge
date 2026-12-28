"""The bill as a PDF: one HTML template, two stylesheets (A4 and the 80 mm roll), WeasyPrint.

Nothing is stored. A document is rendered on demand from the rows written when the bill was
issued (service.load_bill): no current setting, menu name or profile is read, so an old bill
prints the same content for good, and a void one carries its watermark. What a document says is
fixed by TEMPLATE_VERSION: a change of wording or fields is a new directory under
templates/billing/ and a new version; bill.template_version says which one a bill uses.

Fonts come from files in fonts/ through @font-face, never from the machine. Rendering takes on
the order of a hundred milliseconds: call it outside any database transaction.

WeasyPrint is imported where it is used, not at the top: it loads Pango and HarfBuzz from the
system, and a machine without them must still be able to import this module, and so the API.
"""
import atexit
import base64
import threading
from datetime import timezone as dt_timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from django.http import HttpResponse
from django.template import Context, Engine

TEMPLATES = ("A4", "THERMAL_80")
HERE = Path(__file__).resolve().parent
FONT_DIR = HERE / "fonts"
# Latin first: digits, punctuation and the rupee sign come from Noto Sans; each Indian script
# falls back, glyph by glyph, to its own family.
FONT_FAMILIES = ("NotoSans", "NotoSansDevanagari", "NotoSansBengali", "NotoSansGujarati", "NotoSansGurmukhi",
                 "NotoSansKannada", "NotoSansMalayalam", "NotoSansOriya", "NotoSansTamil", "NotoSansTelugu")
TITLES = {"TAX_INVOICE": "Tax Invoice", "BILL_OF_SUPPLY": "Bill of Supply", "BILL": "Bill"}
COMPOSITION_STATEMENT = "composition taxable person, not eligible to collect tax on supplies"
# An outlet may call these four by its own names; everything else on a bill is fixed.
WORDS = {"table": "Table", "subtotal": "Subtotal", "total": "Total", "paid": "PAID"}
METHODS = {"CASH": "Cash", "CARD_OFFLINE": "Card", "UPI_OFFLINE": "UPI", "OTHER": "Other",
           "CARD_ONLINE": "Card online", "UPI_ONLINE": "UPI online", "OTHER_ONLINE": "Online payment"}
LOGO_CACHE_SECONDS = 3600
LONG_PAGE_MM = 2500        # the first pass of the roll: long enough for any bill
PX_PER_MM = 96 / 25.4      # CSS pixels, the unit WeasyPrint reports positions in

_engine = Engine(dirs=[str(HERE / "templates")], autoescape=True)
# One render at a time per process: the font configuration below is shared between renders.
_render_lock = threading.Lock()

ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen "
        "Sixteen Seventeen Eighteen Nineteen").split()
TENS = "Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_hundred(number):
    if number < 20:
        return ONES[number]
    return TENS[number // 10 - 2] + (f"-{ONES[number % 10]}" if number % 10 else "")


def _below_thousand(number):
    words = [f"{ONES[number // 100]} Hundred"] if number >= 100 else []
    if number % 100:
        words.append(_below_hundred(number % 100))
    return " ".join(words)


def _in_words(number):
    """A non-negative whole number in Indian numbering: crore, lakh, thousand, hundred."""
    if number == 0:
        return "Zero"
    words = []
    crore, number = divmod(number, 10_000_000)
    lakh, number = divmod(number, 100_000)
    thousand, number = divmod(number, 1000)
    if crore:
        words.append(f"{_in_words(crore)} Crore")
    if lakh:
        words.append(f"{_below_hundred(lakh)} Lakh")
    if thousand:
        words.append(f"{_below_hundred(thousand)} Thousand")
    if number:
        words.append(_below_thousand(number))
    return " ".join(words)


def amount_in_words(paise):
    """11670000 -> 'Rupees One Lakh Sixteen Thousand Seven Hundred Only'."""
    if type(paise) is not int or paise < 0:
        raise ValueError("an amount in words needs a non-negative int of paise")
    rupees, rest = divmod(paise, 100)
    tail = f" and Paise {_below_hundred(rest)}" if rest else ""
    return f"Rupees {_in_words(rupees)}{tail} Only"


def money(paise):
    """Two decimals with Indian digit grouping: 12345678 -> '1,23,456.78'."""
    sign, paise = ("-" if paise < 0 else ""), abs(paise)
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    head, last3 = digits[:-3], digits[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}{','.join([*groups, last3])}.{rest:02d}"


def percent(basis_points):
    """250 -> '2.5', 900 -> '9', 25 -> '0.25'."""
    return f"{basis_points // 100}.{basis_points % 100:02d}".rstrip("0").rstrip(".")


def _when(moment, zone):
    return moment.astimezone(zone).strftime("%d %b %Y, %I:%M %p")


def _display_lines(lines):
    """The lines as printed. Identical lines (same item, variant, modifiers, SAC, rate and price,
    no line adjustment) are merged; the stored rows are not changed."""
    shown, merged = [], {}
    for line in lines:
        plain = line["line_discount_paise"] == 0 and line["complimentary_qty"] == 0
        key = (line["item_name"], line["variant_name"], line["modifiers_text"], line["hsn_sac"],
               line["tax_rate_bp"], line["unit_price_paise"])
        if plain and key in merged:
            merged[key]["quantity"] += line["quantity"]
            merged[key]["gross_paise"] += line["gross_paise"]
            continue
        complimentary = line["unit_price_paise"] * line["complimentary_qty"]
        entry = {
            "item_name": line["item_name"], "variant_name": line["variant_name"],
            "modifiers_text": line["modifiers_text"], "hsn_sac": line["hsn_sac"],
            "unit_price_paise": line["unit_price_paise"], "quantity": line["quantity"],
            "gross_paise": line["gross_paise"], "complimentary_qty": line["complimentary_qty"],
            "complimentary_paise": complimentary, "discount_paise": line["line_discount_paise"] - complimentary,
        }
        shown.append(entry)
        if plain:
            merged[key] = entry
    # Strings only: the template engine would run numbers through Django's localisation.
    return [{
        "serial": str(number), "item_name": entry["item_name"], "variant_name": entry["variant_name"],
        "modifiers_text": entry["modifiers_text"], "hsn_sac": entry["hsn_sac"], "quantity": str(entry["quantity"]),
        "unit_price": money(entry["unit_price_paise"]), "amount": money(entry["gross_paise"]),
        "complimentary_qty": str(entry["complimentary_qty"]) if entry["complimentary_qty"] else "",
        "complimentary": money(entry["complimentary_paise"]),
        "discount": money(entry["discount_paise"]) if entry["discount_paise"] else "",
    } for number, entry in enumerate(shown, start=1)]


def _tenders(payments, credit_note):
    """What the guest handed over: every payment that was not taken back, then any refund."""
    reversed_ids = {row["reverses_payment_id"] for row in payments if row["reverses_payment_id"]}
    shown = []
    for row in payments:
        if row["reverses_payment_id"] or row["id"] in reversed_ids:
            continue  # a mistake and its correction cancel out: neither is printed
        label = METHODS[row["method"]]
        if row["method"] == "OTHER":
            label, reference = row["reference"], ""
        else:
            reference = row["reference"]
        if row["credit_note_id"]:
            label = f"Refund ({label})"
        shown.append({"label": label, "amount": money(row["amount_paise"]), "reference": reference})
    return shown


def build_context(data, template="A4", logo=None):
    """Everything the template prints, as strings. data: what service.load_bill returns.
    logo: the logo's bytes, or None. Reads nothing else."""
    bill, snapshot = data["bill"], data["bill"]["seller_snapshot"]
    zone = ZoneInfo(data["timezone"])
    contacts = [part for part in (snapshot.get("phone"), snapshot.get("email")) if part]
    tax_invoice = bill["document_type"] == "TAX_INVOICE"
    state_tax = "UTGST" if bill["uses_utgst"] else "SGST"
    paid = sum(row["amount_paise"] for row in data["payments"])
    note = data["credit_note"]
    address = [snapshot["address_line1"], snapshot["address_line2"],
               f"{snapshot['city']}, {snapshot['state_name']} {snapshot['pincode']}"]
    registration = (f"GSTIN: {bill['seller_gstin']}" if bill["seller_gstin"]
                    else f"PAN: {snapshot['pan']}" if snapshot.get("pan") else "")
    bill_discount = next((row for row in data["adjustments"] if row["kind"] == "BILL_DISCOUNT"), None)
    discount_label = "Discount"
    if bill_discount and bill_discount["method"] == "PERCENT":
        discount_label = f"Discount ({percent(bill_discount['value_bp'])}%)"
    groups = [{
        "hsn_sac": group["hsn_sac"], "rate": percent(group["rate_bp"]), "half_rate": percent(group["rate_bp"] // 2),
        "taxable": money(group["taxable_paise"]), "cgst": money(group["cgst_paise"]),
        "state_tax": money(group["sgst_paise"] + group["utgst_paise"]),
        "total_tax": money(group["cgst_paise"] + group["sgst_paise"] + group["utgst_paise"]),
    } for group in data["groups"]]
    round_off = bill["round_off_paise"]
    return {
        "template": template, "thermal": template == "THERMAL_80", "tax_invoice": tax_invoice,
        "title": TITLES[bill["document_type"]],
        "composition_statement": COMPOSITION_STATEMENT if bill["document_type"] == "BILL_OF_SUPPLY" else "",
        "cancelled": bill["status"] == "VOID",
        "logo_uri": _data_uri(logo) if logo else "",
        "trade_name": bill["seller_trade_name"],
        "legal_name": bill["seller_legal_name"] if bill["seller_legal_name"] != bill["seller_trade_name"] else "",
        "address": [part for part in address if part],
        "contact": " · ".join(contacts), "contacts": contacts,
        "registration": registration, "fssai": bill["seller_fssai_number"],
        "certificates": [f"{entry['label']}: {entry['number']}" for entry in snapshot.get("certificates", [])],
        "bill_header": snapshot.get("bill_header", ""), "bill_footer": snapshot.get("bill_footer", ""),
        "words": {**WORDS, **snapshot.get("bill_words", {})},
        "number": bill["invoice_number"], "issued": _when(bill["issued_at"], zone),
        "table_label": bill["table_label"], "replaces": data["replaces_invoice_number"] or "",
        "place_of_supply": f"{snapshot['state_name']} ({bill['seller_state_code']})",
        "buyer": {"name": bill["buyer_name"] or "", "address": bill["buyer_address"] or "",
                  "gstin": bill["buyer_gstin"] or ""} if (bill["buyer_name"] or bill["buyer_gstin"]) else None,
        "lines": _display_lines(data["lines"]),
        "subtotal": money(bill["gross_paise"]),
        "line_discount": money(bill["line_discount_paise"]) if bill["line_discount_paise"] else "",
        "bill_discount": money(bill["bill_discount_paise"]) if bill["bill_discount_paise"] else "",
        "discount_label": discount_label,
        "service_charge": money(bill["service_charge_paise"]) if bill["service_charge_paise"] else "",
        "taxable": money(bill["taxable_paise"]), "state_tax_name": state_tax, "groups": groups,
        "round_off": (("+" if round_off > 0 else "") + money(round_off)) if round_off else "",
        "total": money(bill["total_paise"]), "total_words": amount_in_words(bill["total_paise"]),
        "inclusive": bill["prices_include_tax"],
        "tenders": _tenders(data["payments"], note),
        "due": money(bill["total_paise"] - paid) if bill["status"] == "ISSUED" and paid < bill["total_paise"] else "",
        "paid_at": _when(bill["paid_at"], zone) if bill["status"] == "PAID" else "",
        "credit_note": {
            "title": "Credit Note" if bill["seller_registration_type"] == "REGULAR" else "Refund Note",
            "number": note["credit_note_number"], "issued": _when(note["issued_at"], zone),
        } if note else None,
        "cashier": data["issued_by_name"],
    }


def _data_uri(content):
    if content.startswith(b"\x89PNG"):
        kind = "image/png"
    elif content.startswith(b"\xff\xd8"):
        kind = "image/jpeg"
    elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        kind = "image/webp"
    else:
        kind = "image/svg+xml"
    return f"data:{kind};base64,{base64.b64encode(content).decode('ascii')}"


@lru_cache(maxsize=1)
def _fetcher():
    """What rendering a bill may read: the bundled font files, by their exact URLs, and data: URIs
    (the logo is embedded as one). Nothing else, whatever a name on the bill or a logo says: no
    network, and no other file of this machine (an SVG logo can name images of its own)."""
    from weasyprint.urls import URLFetcher
    fonts = frozenset(path.as_uri() for path in FONT_DIR.glob("*.ttf"))

    class BillFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            if not (url.startswith("data:") or url in fonts):
                raise ValueError("a bill reads nothing but its fonts and its embedded logo")
            return super().fetch(url, headers)

    return BillFetcher(allowed_protocols=("file", "data"))


@lru_cache(maxsize=1)
def _fonts():
    """The font configuration and the @font-face rules, built once per process."""
    from weasyprint import CSS
    from weasyprint.text.fonts import FontConfiguration
    configuration = FontConfiguration()
    rules = []
    for family in FONT_FAMILIES:
        for weight, style in ((400, "Regular"), (700, "Bold")):
            path = FONT_DIR / f"{family}-{style}.ttf"
            if not path.is_file():
                raise RuntimeError(f"Bill font missing: {path}")
            rules.append(f'@font-face {{ font-family: "{family}"; font-weight: {weight}; src: url("{path.as_uri()}"); }}')
    families = ", ".join(f'"{family}"' for family in FONT_FAMILIES)
    rules.append(f"html {{ font-family: {families}; }}")
    return configuration, CSS(string="\n".join(rules), font_config=configuration, url_fetcher=_fetcher())


def __getattr__(name):
    """document.TEMPLATE_VERSION is service.TEMPLATE_VERSION: issue() stamps it on the bill, so it
    is defined once, there. Resolved on first use, because importing the service imports the whole
    API and render_data must work without it."""
    if name == "TEMPLATE_VERSION":
        from api.billing.service import TEMPLATE_VERSION
        return TEMPLATE_VERSION
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@lru_cache(maxsize=8)
def _stylesheet(version, template):
    from weasyprint import CSS
    name = "a4.css" if template == "A4" else "thermal.css"
    configuration, _ = _fonts()
    return CSS(filename=str(HERE / "templates" / "billing" / f"v{version}" / name),
               font_config=configuration, url_fetcher=_fetcher())


@atexit.register
def _clear_render_caches():
    # WeasyPrint removes its temporary font files when this configuration is released.
    # Clear the caches while the font module's cleanup functions are still available.
    _stylesheet.cache_clear()
    _fonts.cache_clear()


def render_data(data, template="A4", logo=None, *, uncompressed=False):
    """PDF bytes for a load_bill-shaped dict. Touches no database, cache or storage.
    uncompressed: leave the PDF's objects readable as text (render_check looks for font names)."""
    from weasyprint import CSS, HTML
    if template not in TEMPLATES:
        raise ValueError(f"unknown bill template {template!r}")
    version = data["bill"]["template_version"]
    markup = _engine.get_template(f"billing/v{version}/bill.html").render(Context(build_context(data, template, logo)))
    with _render_lock:
        configuration, faces = _fonts()
        sheets = [faces, _stylesheet(version, template)]
        html = HTML(string=markup, url_fetcher=_fetcher())
        if template == "THERMAL_80":
            # A roll has no page length: lay the bill out on one very long page, see where it
            # ends, and render again on a page exactly that long.
            long_page = CSS(string=f"@page {{ size: 80mm {LONG_PAGE_MM}mm; }}")
            draft = html.render(stylesheets=[*sheets, long_page], font_config=configuration)
            if len(draft.pages) == 1 and "bill-end" in draft.pages[0].anchors:
                end_px = draft.pages[0].anchors["bill-end"][1]
                height_mm = int(end_px / PX_PER_MM) + 6  # the bottom margin, rounded up
                sheets.append(CSS(string=f"@page {{ size: 80mm {height_mm}mm; }}"))
            else:  # longer than the long page: keep its pages rather than cut the bill
                sheets.append(long_page)
        return html.write_pdf(stylesheets=sheets, font_config=configuration, uncompressed_pdf=uncompressed)


def _logo(key):
    """The logo's bytes, kept for an hour (asset keys are never reused). None if it cannot be read:
    a bill is printed without its logo rather than not at all."""
    from django.core.cache import cache

    from api.storage import StorageError, get_storage

    if not key:
        return None
    cache_key = f"bill-logo:{key}"
    content = cache.get(cache_key)
    if content is None:
        try:
            content = get_storage().read(key)
        except StorageError:
            return None
        cache.set(cache_key, content, LOGO_CACHE_SECONDS)
    return content


def render(bill_id, template="A4"):
    """PDF bytes for a stored bill, void ones included. The caller has authorized the reader and
    set the tenant context. Call outside transaction.atomic()."""
    from api.billing import service
    from api.errors import DomainError

    data = service.load_bill(bill_id)
    if data is None:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    return render_loaded(data, template)


def render_loaded(data, template="A4"):
    """PDF bytes for a load_bill-shaped dict, with the logo it names."""
    return render_data(data, template, _logo(data["bill"]["seller_snapshot"].get("logo_key")))


def pdf_response(pdf, invoice_number):
    """The response of every route that serves a bill. Never cached, never sent on as a referrer."""
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{invoice_number.replace("/", "-")}.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def sample_data():
    """A canned bill in the shape of service.load_bill, with item names in three Indian scripts.
    For `python -m api.billing.render_check` (the image check in CI) and for nothing else."""
    from datetime import datetime
    issued = datetime(2026, 12, 2, 14, 15, tzinfo=dt_timezone.utc)
    line = {"hsn_sac": "996331", "tax_rate_bp": 500, "complimentary_qty": 0, "line_discount_paise": 0,
            "bill_discount_share_paise": 0, "variant_name": "Regular", "modifiers_text": ""}
    lines = [
        {**line, "line_no": 1, "item_name": "Paneer Tikka पनीर टिक्का", "unit_price_paise": 28900, "quantity": 2,
         "gross_paise": 57800, "net_paise": 57800},
        {**line, "line_no": 2, "item_name": "Sambar Vadai சாம்பார் வடை", "unit_price_paise": 24900, "quantity": 1,
         "gross_paise": 24900, "net_paise": 24900},
        {**line, "line_no": 3, "item_name": "Pesarattu పెసరట్టు", "unit_price_paise": 5500, "quantity": 3,
         "gross_paise": 16500, "net_paise": 16500},
        {**line, "line_no": 4, "item_name": "Sweet Lassi", "unit_price_paise": 11900, "quantity": 1,
         "gross_paise": 11900, "net_paise": 11900},
    ]
    bill = {
        "id": "00000000-0000-0000-0000-000000000001", "status": "PAID", "document_type": "TAX_INVOICE",
        "invoice_number": "INV/2627/000001", "table_label": "T1", "issued_at": issued, "paid_at": issued,
        "seller_registration_type": "REGULAR", "seller_legal_name": "Sample Foods Private Limited",
        "seller_trade_name": "Sample Kitchen", "seller_gstin": "29ABCDE1234F1ZW",
        "seller_fssai_number": "12345678901234", "seller_state_code": "29", "uses_utgst": False,
        "seller_snapshot": {"address_line1": "12 MG Road", "address_line2": "", "city": "Bengaluru",
                            "state_name": "Karnataka", "pincode": "560001", "phone": "", "email": "", "pan": None,
                            "certificates": [], "bill_header": "", "bill_footer": "Thank you", "logo_key": None,
                            "profile_version": 1},
        "buyer_name": None, "buyer_gstin": None, "buyer_address": None,
        "prices_include_tax": False, "round_to_rupee": True, "calc_version": 1, "template_version": 2,
        "gross_paise": 111100, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 111100,
        "service_charge_paise": 0, "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778,
        "utgst_paise": 0, "round_off_paise": 44, "total_paise": 116700,
    }
    group = {"rate_bp": 500, "hsn_sac": "996331", "base_paise": 111100, "service_charge_share_paise": 0,
             "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778, "utgst_paise": 0}
    payment = {"id": "p1", "method": "CASH", "amount_paise": 116700, "reference": "", "reverses_payment_id": None,
               "credit_note_id": None}
    return {"bill": bill, "lines": lines, "groups": [group], "adjustments": [], "payments": [payment],
            "credit_note": None, "replaces_invoice_number": None, "timezone": "Asia/Kolkata",
            "issued_by_name": "Asha"}
