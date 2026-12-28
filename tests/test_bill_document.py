"""The bill as a PDF: what it says, for each template and each kind of seller, read back out of
the PDF with pypdf. The first half renders canned data and needs no database; the second half
issues real bills and reads them through the staff route."""
import copy
import io
from datetime import datetime, timezone

import pypdf
import pytest
from django.test import Client, override_settings
from django.utils import timezone as django_timezone
from PIL import Image

from api import storage
from api.billing import document, numbering, service
from api.db import execute, one
from api.security import limits
from tests.billing import GSTIN, enable_billing, issue, pay, served_visit
from tests.factory import member, post, set_ctx, staff_client

COMPOSITION = "composition taxable person, not eligible to collect tax on supplies"
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
# Words that come back out of the PDF exactly as they went in (see the task's note on extraction).
HINDI, TAMIL, TELUGU = "पनीर टिक्का", "சாம்பார் வடை", "పెసరట్టు"
OTHER_SCRIPTS = {"Bengali": "মাছ ভাত", "Gujarati": "ઢોકળા", "Gurmukhi": "ਲੱਸੀ", "Kannada": "ಇಡ್ಲಿ",
                 "Malayalam": "അപ്പം", "Odia": "ଦହି ବରା"}


def text_of(pdf):
    """The PDF's text with every run of white space as one space: the roll wraps long lines."""
    pages = pypdf.PdfReader(io.BytesIO(pdf)).pages
    return " ".join(" ".join(page.extract_text() for page in pages).split())


def fonts_of(pdf):
    """The font families embedded in the first page, without the subset tag and the weight."""
    page = pypdf.PdfReader(io.BytesIO(pdf)).pages[0]
    names = (str(entry.get_object()["/BaseFont"]) for entry in page["/Resources"]["/Font"].values())
    return {name.lstrip("/").split("+")[-1].split("-")[0] for name in names}


def canned(**bill):
    """document.sample_data() with columns of the bill row replaced."""
    data = copy.deepcopy(document.sample_data())
    data["bill"].update(bill)
    return data


def untaxed(document_type, registration_type, **bill):
    """The sample bill as issued by a seller that charges no tax."""
    data = canned(document_type=document_type, seller_registration_type=registration_type, cgst_paise=0,
                  sgst_paise=0, round_off_paise=0, total_paise=111100, **bill)
    data["groups"] = [{**data["groups"][0], "rate_bp": 0, "cgst_paise": 0, "sgst_paise": 0}]
    data["lines"] = [{**line, "tax_rate_bp": 0} for line in data["lines"]]
    data["payments"][0]["amount_paise"] = 111100
    return data


# --- amounts ------------------------------------------------------------------------------------

@pytest.mark.parametrize("paise, words", [
    (0, "Rupees Zero Only"),
    (100, "Rupees One Only"),
    (1900, "Rupees Nineteen Only"),
    (116700, "Rupees One Thousand One Hundred Sixty-Seven Only"),
    (50525, "Rupees Five Hundred Five and Paise Twenty-Five Only"),
    (5, "Rupees Zero and Paise Five Only"),
    (10000000, "Rupees One Lakh Only"),
    (1234567800, "Rupees One Crore Twenty-Three Lakh Forty-Five Thousand Six Hundred Seventy-Eight Only"),
    (25000000000, "Rupees Twenty-Five Crore Only"),
    (1000000000000, "Rupees One Thousand Crore Only"),
])
def test_amount_in_words_uses_indian_numbering(paise, words):
    assert document.amount_in_words(paise) == words


def test_amount_in_words_refuses_floats_and_negative_amounts():
    for bad in (1167.0, -100, "100", True):
        with pytest.raises(ValueError):
            document.amount_in_words(bad)


def test_money_groups_digits_the_indian_way_and_percentages_drop_trailing_zeros():
    assert [document.money(paise) for paise in (0, 5, 116700, 12345678, 1234567800, -36)] == [
        "0.00", "0.05", "1,167.00", "1,23,456.78", "1,23,45,678.00", "-0.36"]
    assert [document.percent(bp) for bp in (250, 900, 500, 1800, 25, 0)] == ["2.5", "9", "5", "18", "0.25", "0"]


# --- what each document says (canned data, no database) ------------------------------------------

# Every version bills were ever issued with keeps printing, whatever the current one looks like.
@pytest.mark.parametrize("version", (1, 2))
@pytest.mark.parametrize("template", document.TEMPLATES)
def test_a_tax_invoice_prints_every_field_in_order(template, version):
    text = text_of(document.render_data(canned(template_version=version), template))
    line = (["2 × 289.00, SAC 996331 578.00"] if (template, version) == ("THERMAL_80", 2)
            else ["996331", "2 289.00 578.00"])
    expected = ["Sample Kitchen", "Sample Foods Private Limited", "12 MG Road", "Bengaluru, Karnataka 560001",
                f"GSTIN: {GSTIN}", "FSSAI Lic. No. 12345678901234", "Tax Invoice", "INV/2627/000001",
                "02 Dec 2026, 07:45 PM", "Table T1", "Place of supply Karnataka (29)", *line,
                "Subtotal 1,111.00", "Taxable value 1,111.00", "CGST @ 2.5% 27.78",
                "SGST @ 2.5% 27.78", "Round-off +0.44", "Total ₹ 1,167.00",
                "Tax is not payable on reverse charge", "Cash 1,167.00", "PAID 02 Dec 2026, 07:45 PM", "Thank you",
                "This is a computer-generated document and does not require a signature.", "Billed by Asha"]
    positions = [text.find(part) for part in expected]
    assert -1 not in positions, [part for part, at in zip(expected, positions) if at == -1]
    assert positions == sorted(positions), "the blocks are out of print order"
    for absent in (COMPOSITION, "CANCELLED", "UTGST", "Prices are inclusive of GST", "Amount due", "Replaces",
                   "Billed to", "Tip", "PAN:"):
        assert absent not in text, absent


def test_the_total_in_words_and_the_tax_summary_are_on_the_a4_page():
    a4 = text_of(document.render_data(canned(), "A4"))
    assert "Rupees One Thousand One Hundred Sixty-Seven Only" in a4
    assert "SAC Rate Taxable value CGST SGST Total tax" in a4 and "996331 5% 1,111.00 27.78 27.78 55.56" in a4
    roll = text_of(document.render_data(canned(), "THERMAL_80"))
    assert "Total tax" not in roll           # the roll has no summary table: the rates are on the tax lines
    assert "Rupees One Thousand One Hundred" in roll and "SAC 996331" in roll


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_item_names_in_indian_scripts_and_the_rupee_sign_survive(template):
    text = text_of(document.render_data(canned(), template))
    for words in (HINDI, TAMIL, TELUGU, "₹"):
        assert words in text, words


def test_every_bundled_script_is_drawn_with_its_own_font():
    data = canned()
    data["lines"] = [{**data["lines"][0], "line_no": number, "item_name": f"{script} {word}"}
                     for number, (script, word) in enumerate(OTHER_SCRIPTS.items(), start=1)]
    pdf = document.render_data(data, "A4")
    text = text_of(pdf)
    for script, word in OTHER_SCRIPTS.items():
        assert word in text, script
    assert {"NotoSansBengali", "NotoSansGujarati", "NotoSansGurmukhi", "NotoSansKannada", "NotoSansMalayalam",
            "NotoSansOriya"} <= fonts_of(pdf)


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_a_bill_of_supply_opens_with_the_composition_statement_and_shows_no_tax(template):
    text = text_of(document.render_data(untaxed("BILL_OF_SUPPLY", "COMPOSITION"), template))
    assert text.startswith(COMPOSITION)
    assert "Bill of Supply" in text and f"GSTIN: {GSTIN}" in text and "Total ₹ 1,111.00" in text
    for absent in ("Tax Invoice", "CGST", "SGST", "Taxable value", "Place of supply", "reverse charge", "Total tax"):
        assert absent not in text, absent


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_an_unregistered_seller_issues_a_bill_with_the_pan_and_no_gstin(template):
    data = untaxed("BILL", "UNREGISTERED", seller_gstin=None)
    data["bill"]["seller_snapshot"]["pan"] = "ABCDE1234F"
    text = text_of(document.render_data(data, template))
    assert "PAN: ABCDE1234F" in text and "FSSAI Lic. No. 12345678901234" in text
    assert " Bill No. INV/2627/000001" in text   # the title is the one word
    for absent in ("GSTIN", "Tax Invoice", "Bill of Supply", COMPOSITION, "CGST", "Taxable value"):
        assert absent not in text, absent
    data["bill"]["seller_snapshot"]["pan"] = None
    assert "PAN" not in text_of(document.render_data(data, template))


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_a_void_bill_is_marked_cancelled_and_says_nothing_about_payment(template):
    data = canned(status="VOID", paid_at=None)
    data["payments"] = []
    text = text_of(document.render_data(data, template))
    assert text.count("CANCELLED") == 2          # across the page, and under the title
    assert "PAID" not in text and "Amount due" not in text and "INV/2627/000001" in text


def test_a_union_territory_prints_utgst_and_inclusive_prices_print_the_note():
    data = canned(uses_utgst=True, seller_state_code="04", sgst_paise=0, utgst_paise=2778)
    data["bill"]["seller_snapshot"]["state_name"] = "Chandigarh"
    data["groups"] = [{**data["groups"][0], "sgst_paise": 0, "utgst_paise": 2778}]
    text = text_of(document.render_data(data, "A4"))
    assert "UTGST @ 2.5% 27.78" in text and "Place of supply Chandigarh (04)" in text and "SGST" not in text
    assert "SAC Rate Taxable value CGST UTGST Total tax" in text

    inclusive = canned(prices_include_tax=True, gross_paise=80900, net_paise=80900, taxable_paise=77048,
                       cgst_paise=1926, sgst_paise=1926, round_off_paise=0, total_paise=80900)
    inclusive["groups"] = [{**inclusive["groups"][0], "base_paise": 80900, "taxable_paise": 77048,
                            "cgst_paise": 1926, "sgst_paise": 1926}]
    text = text_of(document.render_data(inclusive, "THERMAL_80"))
    assert "Prices are inclusive of GST" in text and "Taxable value 770.48" in text and "Round-off" not in text


def full_bill():
    """An issued, part-paid reissue with a buyer, every kind of adjustment, a corrected tender,
    certificates and a header."""
    data = canned(status="ISSUED", paid_at=None, buyer_name="Acme Traders", buyer_gstin="27AAPFU0939F1ZV",
                  buyer_address="4 Fort Road, Mumbai", gross_paise=159300, line_discount_paise=17675,
                  bill_discount_paise=14163, net_paise=127462, service_charge_paise=12746, taxable_paise=140208,
                  cgst_paise=3505, sgst_paise=3505, round_off_paise=-18, total_paise=147200)
    data["bill"]["seller_snapshot"].update(
        phone="080 4000 1234", email="hello@sample.example", bill_header="Open 11 am to 11 pm",
        certificates=[{"label": "Halal", "number": "HC-778"}, {"label": "ISO 22000", "number": "Q-91"}])
    base = {"hsn_sac": "996331", "tax_rate_bp": 500, "variant_name": "Regular", "modifiers_text": "",
            "complimentary_qty": 0, "line_discount_paise": 0}
    data["lines"] = [
        {**base, "line_no": 1, "item_name": "Butter Chicken", "unit_price_paise": 42500, "quantity": 1,
         "gross_paise": 42500, "bill_discount_share_paise": 4250, "net_paise": 38250},
        {**base, "line_no": 2, "item_name": "Veg Pulao", "unit_price_paise": 18500, "quantity": 1, "gross_paise": 18500,
         "modifiers_text": "Extra cheese, No onion", "line_discount_paise": 2775, "bill_discount_share_paise": 1573,
         "net_paise": 14152},
        {**base, "line_no": 3, "item_name": "Butter Chicken", "unit_price_paise": 42500, "quantity": 1,
         "gross_paise": 42500, "bill_discount_share_paise": 4250, "net_paise": 38250},
        {**base, "line_no": 4, "item_name": "Roti", "unit_price_paise": 6500, "quantity": 4, "gross_paise": 26000,
         "bill_discount_share_paise": 2600, "net_paise": 23400},
        {**base, "line_no": 5, "item_name": "Gulab Jamun", "unit_price_paise": 14900, "quantity": 2,
         "gross_paise": 29800, "complimentary_qty": 1, "line_discount_paise": 14900,
         "bill_discount_share_paise": 1490, "net_paise": 13410},
    ]
    data["groups"] = [{"rate_bp": 500, "hsn_sac": "996331", "base_paise": 140208, "service_charge_share_paise": 12746,
                       "taxable_paise": 140208, "cgst_paise": 3505, "sgst_paise": 3505, "utgst_paise": 0}]
    data["adjustments"] = [
        {"kind": "LINE_DISCOUNT", "method": "PERCENT", "value_bp": 1500, "value_paise": None, "amount_paise": 2775},
        {"kind": "COMPLIMENTARY", "method": None, "value_bp": None, "value_paise": None, "amount_paise": 14900},
        {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 1000, "value_paise": None, "amount_paise": 14163},
        {"kind": "SERVICE_CHARGE", "method": "PERCENT", "value_bp": 1000, "value_paise": None, "amount_paise": 12746},
    ]
    tender = {"reference": "", "reverses_payment_id": None, "credit_note_id": None}
    data["payments"] = [
        {**tender, "id": "p1", "method": "CARD_OFFLINE", "amount_paise": 50000, "reference": "SLIP-1"},
        {**tender, "id": "p2", "method": "CARD_OFFLINE", "amount_paise": -50000, "reverses_payment_id": "p1"},
        {**tender, "id": "p3", "method": "UPI_OFFLINE", "amount_paise": 50000, "reference": "UPI-4471"},
        {**tender, "id": "p4", "method": "OTHER", "amount_paise": 20000, "reference": "Meal voucher"},
    ]
    data["replaces_invoice_number"] = "INV/2627/000000"
    return data


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_buyer_adjustments_tenders_and_the_amount_due(template):
    text = text_of(document.render_data(full_bill(), template))
    for part in ("080 4000 1234", "hello@sample.example", "Halal: HC-778", "ISO 22000: Q-91", "Open 11 am to 11 pm",
                 "Replaces INV/2627/000000", "Billed to Acme Traders 4 Fort Road, Mumbai GSTIN: 27AAPFU0939F1ZV",
                 "Extra cheese, No onion", "Item discount: -27.75", "Complimentary × 1: -149.00",
                 "Subtotal 1,593.00", "Complimentary and item discounts -176.75", "Discount (10%) -141.63",
                 "Service charge (voluntary) 127.46", "Taxable value 1,402.08", "CGST @ 2.5% 35.05",
                 "Round-off -0.18", "Total ₹ 1,472.00", "UPI UPI-4471 500.00", "Meal voucher 200.00",
                 "Amount due ₹ 772.00"):
        assert part in text, part
    assert text.count("Butter Chicken") == 1
    assert ("2 425.00 850.00" if template == "A4" else "2 × 425.00, SAC 996331 850.00") in text      # two identical lines, printed as one
    assert "SLIP-1" not in text and "PAID" not in text                          # the corrected tender is not printed


@pytest.mark.parametrize("method, label", [("CARD_ONLINE", "Card online"), ("UPI_ONLINE", "UPI online"),
                                           ("OTHER_ONLINE", "Online payment")])
def test_a_bill_paid_online_prints_how_and_with_which_reference(method, label):
    data = canned()
    data["payments"][0].update(method=method, reference="pay_ABC123def456GH")
    for template in document.TEMPLATES:
        assert f"{label} pay_ABC123def456GH 1,167.00" in text_of(document.render_data(data, template))


def test_a_credit_note_is_named_on_the_bill_and_is_a_refund_note_for_a_seller_without_gst():
    note = {"credit_note_number": "CRN/2627/000001", "issued_at": datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)}
    refund = {"id": "p2", "method": "CASH", "amount_paise": -116700, "reference": "", "reverses_payment_id": None,
              "credit_note_id": "n1"}
    data = canned()
    data["credit_note"], data["payments"] = note, [*data["payments"], refund]
    text = text_of(document.render_data(data, "A4"))
    assert "Credit Note CRN/2627/000001 dated 03 Dec 2026, 11:30 AM" in text and "Refund (Cash) -1,167.00" in text
    unregistered = untaxed("BILL", "UNREGISTERED", seller_gstin=None)
    unregistered["credit_note"] = note
    assert "Refund Note CRN/2627/000001" in text_of(document.render_data(unregistered, "THERMAL_80"))


def test_the_roll_is_72_mm_of_print_on_one_page_as_long_as_the_bill():
    short = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "THERMAL_80")))
    long = pypdf.PdfReader(io.BytesIO(document.render_data(full_bill(), "THERMAL_80")))
    millimetres = lambda points: float(points) / 72 * 25.4
    for reader in (short, long):
        assert len(reader.pages) == 1 and round(millimetres(reader.pages[0].mediabox.width)) == 80
    assert 100 < millimetres(short.pages[0].mediabox.height) < millimetres(long.pages[0].mediabox.height) < 600
    sheet = pypdf.PdfReader(io.BytesIO(document.render_data(full_bill(), "A4"))).pages
    assert len(sheet) == 1                       # an everyday bill never spills its footer onto a second sheet
    a4 = sheet[0].mediabox
    assert (round(millimetres(a4.width)), round(millimetres(a4.height))) == (210, 297)


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_an_outlet_may_rename_four_words_and_the_rest_keep_their_names(template):
    data = canned()
    data["bill"]["seller_snapshot"]["bill_words"] = {"total": "Grand total", "table": "Seat"}
    text = text_of(document.render_data(data, template))
    assert "Seat T1" in text and "Grand total ₹ 1,167.00" in text and "Subtotal 1,111.00" in text
    assert "Table T1" not in text and "PAID 02 Dec 2026" in text and "Tax Invoice" in text


def test_markup_in_a_name_is_printed_not_interpreted_and_an_unknown_template_is_refused():
    data = canned(seller_trade_name="<b>Bold</b> & Sons")
    data["lines"][3]["item_name"] = '<img src="http://example.invalid/x.png">Lassi'
    text = text_of(document.render_data(data, "A4"))
    assert "<b>Bold</b> & Sons" in text and '<img src="http://example.invalid/x.png">Lassi' in text
    with pytest.raises(ValueError):
        document.render_data(canned(), "LETTER")


def test_a_script_tag_and_an_ampersand_in_any_name_are_text_on_the_page():
    hostile = '<script>alert("x")</script> Tom & Jerry\'s'
    data = canned(seller_trade_name=hostile, buyer_name=hostile, buyer_address="1 <i>Main</i> Road & Co", table_label="<T1>")
    data["lines"][3].update(item_name=hostile, variant_name="<u>Large</u>", modifiers_text="<b>No ice</b> & lemon")
    data["bill"]["seller_snapshot"].update(bill_header="<h1>Header</h1>", bill_footer="</body><script>1</script>",
                                           certificates=[{"label": "<Halal>", "number": "&1"}])
    data["issued_by_name"] = "<Asha>"
    for template in document.TEMPLATES:
        text = text_of(document.render_data(data, template))
        for part in (hostile, "<u>Large</u>", "<b>No ice</b> & lemon", "1 <i>Main</i> Road & Co", "Table <T1>",
                     "<h1>Header</h1>", "</body><script>1</script>", "<Halal>: &1", "Billed by <Asha>"):
            assert part in text, (template, part)
    markup = document._engine.get_template("billing/v2/bill.html").render(
        document.Context(document.build_context(data, "A4")))
    assert "<script>" not in markup and "&lt;script&gt;" in markup and "Tom &amp; Jerry" in markup


def test_rendering_reads_nothing_but_the_bundled_fonts_and_the_embedded_logo(monkeypatch):
    fetcher = document._fetcher()
    font = (document.FONT_DIR / "NotoSans-Regular.ttf").as_uri()
    for refused in ("file:///etc/passwd", "http://example.invalid/logo.png", "https://example.invalid/logo.png",
                    "ftp://example.invalid/x", font.replace("NotoSans-Regular.ttf", "README.md"),
                    font.replace("/NotoSans-Regular.ttf", "/../document.py"), font + "/../../document.py"):
        with pytest.raises(ValueError):
            fetcher.fetch(refused)
    assert fetcher.fetch(font).status in (None, 200) and fetcher.fetch("data:text/plain;base64,aGk=") is not None

    # A logo that names other files and hosts: asked for, refused, and the bill is printed all the same.
    asked = []
    real = type(fetcher).fetch

    def recording(self, url, headers=None):
        asked.append(url)
        return real(self, url, headers)
    monkeypatch.setattr(type(fetcher), "fetch", recording)

    def no_network(*args, **kwargs):
        raise AssertionError("a bill must render without opening a socket")
    monkeypatch.setattr("socket.socket.connect", no_network)
    logo = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="40" height="20">'
            b'<image href="file:///etc/passwd" width="10" height="10"/>'
            b'<image xlink:href="http://example.invalid/track.png" width="10" height="10"/>'
            b'<rect width="40" height="20" fill="red"/></svg>')
    data = canned(seller_trade_name="file:///etc/passwd")
    data["lines"][3]["item_name"] = 'url(http://example.invalid/a.png) <img src="file:///etc/hosts">'
    pdf = document.render_data(data, "A4", logo=logo)
    text = text_of(pdf)
    assert pdf.startswith(b"%PDF") and "INV/2627/000001" in text and "root:" not in text
    outside = [url for url in asked if not url.startswith("data:") and "/api/billing/fonts/" not in url]
    assert sorted(outside) == ["file:///etc/passwd", "http://example.invalid/track.png"]   # asked by the logo, and refused


def test_a_logo_is_embedded_and_bundled_fonts_are_the_only_fonts():
    buffer = io.BytesIO()
    Image.new("RGB", (120, 60), "tomato").save(buffer, format="PNG")
    with_logo = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "A4", logo=buffer.getvalue())))
    assert len(with_logo.pages[0].images) == 1
    plain = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "A4")))
    assert len(plain.pages[0].images) == 0
    fonts = fonts_of(document.render_data(canned(), "A4"))
    # Nothing came from a font of the machine, and each script of the sample used its own family.
    assert fonts == {"NotoSans", "NotoSansDevanagari", "NotoSansTamil", "NotoSansTelugu"}


def test_the_logo_is_read_through_storage_once_an_hour_and_a_missing_one_is_skipped(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        storage.LocalStorage().save("uploaded/t/logo.png", b"\x89PNG-bytes", "image/png")
        assert document._logo("uploaded/t/logo.png") == b"\x89PNG-bytes"
        storage.LocalStorage().delete("uploaded/t/logo.png")
        assert document._logo("uploaded/t/logo.png") == b"\x89PNG-bytes"   # from the cache
        assert document._logo("uploaded/t/never.png") is None and document._logo(None) is None


# --- real bills, through the staff route --------------------------------------------------------

def pdf_url(bill_id, template=None):
    return f"/api/v1/staff/bills/{bill_id}/pdf" + (f"?template={template}" if template else "")


def year_label():
    """Today's financial year as a bill number carries it, e.g. '2627': these bills are issued now."""
    fy = numbering.fy_start_year(django_timezone.now(), "Asia/Kolkata")
    return f"{fy % 100:02d}{(fy + 1) % 100:02d}"


def test_a_cashier_downloads_the_issued_bill_in_both_templates(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    _, cashier = member(alpha, "CASHIER", "kiran")
    for template, summary in (("A4", True), ("THERMAL_80", False), (None, False)):   # the outlet's default is the roll
        response = cashier.get(pdf_url(bill_id, template))
        assert response.status_code == 200, response.content[:200]
        assert response["Content-Type"] == "application/pdf" and response.content.startswith(b"%PDF")
        assert response["Cache-Control"] == "private, no-store" and response["Referrer-Policy"] == "no-referrer"
        assert response["Content-Disposition"] == f'inline; filename="INV-{year_label()}-000001.pdf"'
        text = text_of(response.content)
        # Two Biryani at 299.00, 5% GST: taxable 598.00, each half 14.95, total 627.90, rounded to 628.00.
        for part in ("Tax Invoice", f"INV/{year_label()}/000001", f"GSTIN: {GSTIN}", "FSSAI Lic. No.", "Table T1", "Biryani",
                     "2 299.00 598.00" if summary else "2 × 299.00, SAC 996331 598.00", "Taxable value 598.00", "CGST @ 2.5% 14.95", "SGST @ 2.5% 14.95",
                     "Round-off +0.10", "Total ₹ 628.00", "Amount due ₹ 628.00"):
            assert part in text, (template, part)
        assert ("Total tax" in text) is summary
    assert cashier.get(pdf_url(bill_id, "LETTER")).status_code == 422


def test_the_paid_bill_says_paid_and_the_void_one_cancelled(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    owner = staff_client(alpha.owner_email)
    pay(alpha, bill_id)
    text = text_of(owner.get(pdf_url(bill_id, "A4")).content)
    assert "Cash 628.00" in text and "PAID" in text and "Amount due" not in text and "CANCELLED" not in text

    second_bill = issue(alpha, served_visit(alpha, key="order-key-two")["visit_id"])
    voided = owner.post(f"/api/v1/staff/bills/{second_bill}/void", data='{"reason": "Wrong table"}',
                        content_type="application/json")
    assert voided.status_code == 200, voided.content
    text = text_of(owner.get(pdf_url(second_bill, "THERMAL_80")).content)
    assert text.count("CANCELLED") == 2 and f"INV/{year_label()}/000002" in text and "Wrong table" not in text


@pytest.mark.parametrize("registration_type, title", [("COMPOSITION", "Bill of Supply"), ("UNREGISTERED", "Bill")])
def test_sellers_without_gst_on_the_bill_issue_their_own_document(alpha, registration_type, title):
    enable_billing(alpha, registration_type=registration_type)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    text = text_of(staff_client(alpha.owner_email).get(pdf_url(bill_id, "A4")).content)
    assert title in text and "Total ₹ 598.00" in text and "CGST" not in text and "Tax Invoice" not in text
    assert text.startswith(COMPOSITION) is (registration_type == "COMPOSITION")
    assert ("GSTIN" in text) is (registration_type == "COMPOSITION")


def test_an_issued_bill_prints_the_same_after_everything_it_was_made_from_has_changed(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    before = (service.load_bill(bill_id), text_of(owner.get(pdf_url(bill_id, "A4")).content))

    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""UPDATE outlet_legal_profile SET trade_name = 'Renamed Kitchen', legal_name = 'Renamed Foods',
                      address_line1 = '99 New Road', bill_footer = 'New footer', version = version + 1
               WHERE outlet_id = %s""", [alpha.outlet_id])
    execute("UPDATE tax_category SET name = 'Renamed rate' WHERE tenant_id = %s", [alpha.tenant_id])
    execute("UPDATE menu_item SET name = 'Renamed dish' WHERE id = %s", [alpha.item_id])
    execute("UPDATE dining_table SET label = 'T99' WHERE id = %s", [alpha.table_id])
    execute("""UPDATE outlet_billing_settings SET prices_include_tax = true, round_to_rupee = false,
                      invoice_prefix = 'NEW', version = version + 1 WHERE outlet_id = %s""", [alpha.outlet_id])
    execute("UPDATE outlet SET timezone = 'Asia/Kolkata', name = 'Renamed outlet' WHERE id = %s", [alpha.outlet_id])

    assert service.load_bill(bill_id) == before[0]
    after = text_of(owner.get(pdf_url(bill_id, "A4")).content)
    assert after == before[1] and "Renamed" not in after and "T99" not in after and "New footer" not in after


def test_an_owner_sees_a_profile_on_paper_before_saving_it(alpha):
    owner = staff_client(alpha.owner_email)
    url = f"/api/v1/staff/outlets/{alpha.outlet_id}/legal-profile"
    typed = {"registration_type": "REGULAR", "legal_name": "Sample Foods LLP", "trade_name": "The Copper Pot",
             "gstin": GSTIN, "fssai_number": "12345678901234", "address_line1": "4 Lake Road", "city": "Bengaluru",
             "state_code": "29", "pincode": "560001", "bill_footer": "See you soon", "bill_words": {"total": "Amount to pay"}}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    counted = """SELECT (SELECT count(*) FROM bill) AS bills, (SELECT count(*) FROM invoice_series) AS series,
                        (SELECT count(*) FROM audit_event) AS audits, (SELECT count(*) FROM domain_event) AS events"""
    before, saved = one(counted), owner.get(url).json()["profile"]

    for template, width_mm in (("THERMAL_80", 80), ("A4", 210)):
        response = post(owner, f"{url}/preview?template={template}", typed)
        assert response.status_code == 200 and response["Content-Type"] == "application/pdf", response.content
        page = pypdf.PdfReader(io.BytesIO(response.content)).pages[0]
        assert abs(float(page.mediabox.width) / 72 * 25.4 - width_mm) < 1
        text = text_of(response.content)
        for words in ("The Copper Pot", "Tax Invoice", "SAMPLE", "See you soon", "Amount to pay", "CGST @ 2.5%", "924.00"):
            assert words in text, (template, words)
    untaxed_seller = text_of(post(owner, f"{url}/preview?template=A4", {**typed, "registration_type": "COMPOSITION"}).content)
    assert COMPOSITION in untaxed_seller and "880.00" in untaxed_seller and "CGST" not in untaxed_seller

    refused = post(owner, f"{url}/preview", {**typed, "gstin": GSTIN[:-1] + "X"})
    assert (refused.status_code, refused.json()["code"]) == (422, "INVALID_GSTIN")
    _, manager = member(alpha, "MANAGER", "meera")
    assert post(manager, f"{url}/preview", typed).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert owner.get(url).json()["profile"] == saved
    after = one(counted)
    assert {key: after[key] for key in ("bills", "series", "events")} == {key: before[key] for key in ("bills", "series", "events")}


def test_every_role_of_the_outlet_reads_the_pdf_and_nobody_else(alpha, beta):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    for role, name in (("MANAGER", "meera"), ("CASHIER", "kiran"), ("WAITER", "ravi"), ("KITCHEN", "anil")):
        _, client = member(alpha, role, name)
        assert client.get(pdf_url(bill_id)).status_code == 200, role
    assert Client().get(pdf_url(bill_id)).status_code == 401
    outsider = staff_client(beta.owner_email).get(pdf_url(bill_id))
    assert outsider.status_code == 403 and outsider.json()["code"] == "FORBIDDEN"
    assert b"%PDF" not in outsider.content


def test_the_pdf_route_answers_a_browser_and_a_pdf_only_client_and_errors_stay_json(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    owner = staff_client(alpha.owner_email)
    for accept in ("application/pdf", BROWSER_ACCEPT, "*/*"):
        response = owner.get(pdf_url(bill_id), HTTP_ACCEPT=accept)
        assert response.status_code == 200 and response["Content-Type"] == "application/pdf", accept
    refused = Client().get(pdf_url(bill_id), HTTP_ACCEPT="application/pdf")
    assert refused.status_code == 401 and refused["Content-Type"] == "application/json"
    assert refused.json()["code"] == "AUTH_REQUIRED"
    # A route that was not declared with pdf=True still negotiates JSON only.
    assert owner.get(f"/api/v1/staff/bills/{bill_id}", HTTP_ACCEPT="application/pdf").status_code == 406


def test_pdf_downloads_are_limited_per_person(alpha, frozen_limit_clock, monkeypatch):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    monkeypatch.setattr(limits, "BILL_PDF_STAFF", limits.Limit("bill_pdf_staff", 2, 60))
    owner = staff_client(alpha.owner_email)
    assert [owner.get(pdf_url(bill_id)).status_code for _ in range(3)] == [200, 200, 429]
    _, cashier = member(alpha, "CASHIER", "kiran")
    assert cashier.get(pdf_url(bill_id)).status_code == 200   # another person has their own allowance


def test_rendering_never_goes_to_the_network_and_reads_only_stored_rows(alpha, monkeypatch):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT template_version FROM bill WHERE id = %s", [bill_id])["template_version"] == document.TEMPLATE_VERSION

    def refuse(*args, **kwargs):
        raise AssertionError("a bill must render without opening a socket")
    monkeypatch.setattr("socket.socket.connect", refuse)
    monkeypatch.setattr(service, "load_bill", lambda _: document.sample_data())
    assert document.render(bill_id, "A4").startswith(b"%PDF")
