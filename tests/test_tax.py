"""api/billing/tax.py: the worked examples of the design, to the paisa, and the properties that
hold for every bill. No database: the module is a pure function of integers."""
import random

import pytest
from hypothesis import given, settings as hypothesis_settings
from hypothesis import strategies as st

from api.billing.tax import Adjustment, Line, Seller, Settings, allocate, compute, rhu

REGULAR = Seller("REGULAR", False)
EXCLUSIVE = Settings(prices_include_tax=False, round_to_rupee=True)
INCLUSIVE = Settings(prices_include_tax=True, round_to_rupee=True)
MONEY = ("gross_paise", "line_discount_paise", "bill_discount_paise", "net_paise", "service_charge_paise",
         "taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "round_off_paise", "total_paise")


def line(number, rupees_paise, quantity, rate_bp=500, hsn_sac="996331"):
    return Line(number, f"line-{number}", rupees_paise, quantity, rate_bp, hsn_sac)


def money(figures):
    return {name: getattr(figures, name) for name in MONEY}


# --- the worked examples of the design, section 2 ----------------------------------------------

def test_example_a_exclusive_prices_at_5_percent():
    figures = compute([line(1, 28900, 2), line(2, 24900, 1), line(3, 5500, 3), line(4, 11900, 1)], [], EXCLUSIVE, REGULAR)
    assert money(figures) == {
        "gross_paise": 111100, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 111100,
        "service_charge_paise": 0, "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778,
        "utgst_paise": 0, "round_off_paise": 44, "total_paise": 116700}
    assert [entry.gross_paise for entry in figures.lines] == [57800, 24900, 16500, 11900]


def test_example_b_inclusive_prices_never_change_what_the_guest_pays():
    figures = compute([line(1, 35000, 1), line(2, 18000, 2), line(3, 9900, 1)], [], INCLUSIVE, REGULAR)
    assert money(figures) == {
        "gross_paise": 80900, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 80900,
        "service_charge_paise": 0, "taxable_paise": 77048, "cgst_paise": 1926, "sgst_paise": 1926,
        "utgst_paise": 0, "round_off_paise": 0, "total_paise": 80900}
    assert rhu(77048 * 250, 10000) == 1926  # the check in the design: 770.48 at 2.5% is 19.26


def test_example_c_a_complimentary_unit_a_line_discount_and_a_bill_discount():
    adjustments = [Adjustment("LINE_DISCOUNT", "line-2", "PERCENT", value_bp=1500),
                   Adjustment("COMPLIMENTARY", "line-4", units=1),
                   Adjustment("BILL_DISCOUNT", None, "PERCENT", value_bp=1000)]
    figures = compute([line(1, 42500, 2), line(2, 18500, 1), line(3, 6500, 4), line(4, 14900, 2)],
                      adjustments, EXCLUSIVE, REGULAR)
    assert [(entry.gross_paise, entry.line_discount_paise, entry.bill_discount_share_paise, entry.net_paise)
            for entry in figures.lines] == [(85000, 0, 8500, 76500), (18500, 2775, 1573, 14152),
                                            (26000, 0, 2600, 23400), (29800, 14900, 1490, 13410)]
    assert [entry.complimentary_qty for entry in figures.lines] == [0, 0, 0, 1]
    assert money(figures) == {
        "gross_paise": 159300, "line_discount_paise": 17675, "bill_discount_paise": 14163, "net_paise": 127462,
        "service_charge_paise": 0, "taxable_paise": 127462, "cgst_paise": 3187, "sgst_paise": 3187,
        "utgst_paise": 0, "round_off_paise": -36, "total_paise": 133800}
    assert {entry.adjustment.kind: entry.amount_paise for entry in figures.adjustments} == {
        "LINE_DISCOUNT": 2775, "COMPLIMENTARY": 14900, "BILL_DISCOUNT": 14163}


def test_example_d_specified_premises_with_a_service_charge_the_guest_agreed_to():
    figures = compute([line(1, 65000, 2, 1800), line(2, 32500, 1, 1800), line(3, 18000, 2, 1800)],
                      [Adjustment("SERVICE_CHARGE", None, "PERCENT", value_bp=1000)], EXCLUSIVE, REGULAR)
    assert money(figures) == {
        "gross_paise": 198500, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 198500,
        "service_charge_paise": 19850, "taxable_paise": 218350, "cgst_paise": 19652, "sgst_paise": 19652,
        "utgst_paise": 0, "round_off_paise": 46, "total_paise": 257700}
    assert [(group.rate_bp, group.base_paise, group.service_charge_share_paise) for group in figures.groups] == [
        (1800, 218350, 19850)]


def test_example_e_inclusive_prices_with_a_fixed_discount():
    figures = compute([line(1, 29900, 2), line(2, 12000, 3), line(3, 4500, 2)],
                      [Adjustment("BILL_DISCOUNT", None, "FIXED", value_paise=10000)], INCLUSIVE, REGULAR)
    assert [(entry.bill_discount_share_paise, entry.net_paise) for entry in figures.lines] == [
        (5706, 54094), (3435, 32565), (859, 8141)]
    assert money(figures) == {
        "gross_paise": 104800, "line_discount_paise": 0, "bill_discount_paise": 10000, "net_paise": 94800,
        "service_charge_paise": 0, "taxable_paise": 90286, "cgst_paise": 2257, "sgst_paise": 2257,
        "utgst_paise": 0, "round_off_paise": 0, "total_paise": 94800}


def test_example_f_a_composition_dealer_shows_no_tax():
    figures = compute([line(1, 24950, 1), line(2, 8525, 3)], [], INCLUSIVE, Seller("COMPOSITION", False))
    assert money(figures) == {
        "gross_paise": 50525, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 50525,
        "service_charge_paise": 0, "taxable_paise": 50525, "cgst_paise": 0, "sgst_paise": 0,
        "utgst_paise": 0, "round_off_paise": -25, "total_paise": 50500}
    assert figures.prices_include_tax is False  # ignored for a seller that is not REGULAR
    assert [(group.rate_bp, group.taxable_paise) for group in figures.groups] == [(0, 50525)]


def test_the_tip_example_of_section_3_uses_the_same_allocation():
    assert allocate(15000, [7, 3, 2]) == [8750, 3750, 2500]


# --- single rules -------------------------------------------------------------------------------

def test_rounding_is_half_up_in_integers():
    assert [rhu(a, 2) for a in (0, 1, 2, 3)] == [0, 1, 1, 2]
    assert rhu(111100 * 250, 10000) == 2778   # 27.775 goes up
    assert rhu(127462 * 250, 10000) == 3187   # 31.8655 goes up
    assert rhu(4, 10) == 0 and rhu(5, 10) == 1


def test_allocation_gives_the_spare_paise_to_the_largest_remainders_and_ties_to_the_lower_index():
    assert allocate(100, [1, 1, 1]) == [34, 33, 33]
    assert allocate(14163, [85000, 15725, 26000, 14900]) == [8500, 1573, 2600, 1490]
    assert allocate(0, [5, 0]) == [0, 0]
    assert allocate(7, [0, 3, 0]) == [0, 7, 0]


def test_a_union_territory_charges_utgst_in_place_of_sgst():
    figures = compute([line(1, 10000, 1)], [], EXCLUSIVE, Seller("REGULAR", True))
    assert (figures.cgst_paise, figures.sgst_paise, figures.utgst_paise) == (250, 0, 250)


def test_two_rates_make_two_groups_and_share_the_service_charge():
    figures = compute([line(1, 10001, 1, 500), line(2, 20002, 1, 1800)],
                      [Adjustment("SERVICE_CHARGE", None, "PERCENT", value_bp=1000)], EXCLUSIVE, REGULAR)
    assert figures.service_charge_paise == 3000  # 10% of 300.03 is 30.003
    assert [(group.rate_bp, group.service_charge_share_paise, group.base_paise, group.cgst_paise)
            for group in figures.groups] == [(500, 1000, 11001, 275), (1800, 2000, 22002, 1980)]


def test_without_rounding_the_total_keeps_its_paise():
    figures = compute([line(1, 28900, 2)], [], Settings(False, False), REGULAR)
    assert (figures.round_off_paise, figures.total_paise) == (0, 57800 + 2 * 1445)


def test_a_fixed_discount_never_takes_more_than_there_is():
    figures = compute([line(1, 5000, 1)], [Adjustment("BILL_DISCOUNT", None, "FIXED", value_paise=999999)],
                      EXCLUSIVE, REGULAR)
    assert (figures.bill_discount_paise, figures.net_paise, figures.total_paise) == (5000, 0, 0)


def test_complimentary_units_are_clamped_to_the_units_still_billable():
    figures = compute([line(1, 5000, 2)], [Adjustment("COMPLIMENTARY", "line-1", units=5)], EXCLUSIVE, REGULAR)
    assert (figures.lines[0].complimentary_qty, figures.net_paise) == (2, 0)


def test_an_adjustment_of_a_line_that_is_no_longer_billable_applies_to_nothing():
    figures = compute([line(1, 5000, 1)], [Adjustment("LINE_DISCOUNT", "cancelled-line", "PERCENT", value_bp=5000)],
                      EXCLUSIVE, REGULAR)
    assert figures.adjustments == () and figures.net_paise == 5000


def test_amounts_are_ints_and_nothing_else_is_accepted():
    with pytest.raises(TypeError):
        compute([Line(1, "a", 289.0, 2, 500, "996331")], [], EXCLUSIVE, REGULAR)
    with pytest.raises(TypeError):
        compute([Line(1, "a", 28900, True, 500, "996331")], [], EXCLUSIVE, REGULAR)
    with pytest.raises(TypeError):
        rhu(1.5, 2)
    with pytest.raises(ValueError):
        compute([], [], EXCLUSIVE, REGULAR)
    with pytest.raises(ValueError):
        compute([line(1, 100, 1, rate_bp=501)], [], EXCLUSIVE, REGULAR)
    with pytest.raises(ValueError):
        compute([line(1, 100, 1)], [Adjustment("BILL_DISCOUNT", None, "PERCENT", value_bp=1),
                                    Adjustment("BILL_DISCOUNT", None, "PERCENT", value_bp=2)], EXCLUSIVE, REGULAR)


# --- properties, for generated bills -----------------------------------------------------------

discounts = st.one_of(
    st.none(),
    st.builds(lambda bp: ("PERCENT", bp, None), st.integers(1, 10000)),
    st.builds(lambda paise: ("FIXED", None, paise), st.integers(1, 10_000_000)))
bill_lines = st.lists(
    st.tuples(st.integers(0, 5_000_000), st.integers(1, 20), st.sampled_from([0, 500, 1800]),
              st.sampled_from(["996331", "2106"]), discounts, st.one_of(st.none(), st.integers(1, 25))),
    min_size=1, max_size=40)


def build(rows, bill_discount, service_charge_bp):
    lines, adjustments = [], []
    for number, (price, quantity, rate, hsn_sac, discount, free) in enumerate(rows, start=1):
        lines.append(Line(number, number, price, quantity, rate, hsn_sac))
        if discount:
            adjustments.append(Adjustment("LINE_DISCOUNT", number, discount[0], discount[1], discount[2]))
        if free:
            adjustments.append(Adjustment("COMPLIMENTARY", number, units=free))
    if bill_discount:
        adjustments.append(Adjustment("BILL_DISCOUNT", None, bill_discount[0], bill_discount[1], bill_discount[2]))
    if service_charge_bp:
        adjustments.append(Adjustment("SERVICE_CHARGE", None, "PERCENT", value_bp=service_charge_bp))
    return lines, adjustments


@hypothesis_settings(max_examples=400, deadline=None)
@given(rows=bill_lines, bill_discount=discounts, service_charge_bp=st.one_of(st.none(), st.integers(1, 2000)),
       inclusive=st.booleans(), rounding=st.booleans(), utgst=st.booleans(),
       registration=st.sampled_from(["REGULAR", "COMPOSITION", "UNREGISTERED"]), seed=st.integers(0, 2**32))
def test_every_generated_bill_adds_up(rows, bill_discount, service_charge_bp, inclusive, rounding, utgst,
                                      registration, seed):
    lines, adjustments = build(rows, bill_discount, service_charge_bp)
    settings, seller = Settings(inclusive, rounding), Seller(registration, utgst)
    bill = compute(lines, adjustments, settings, seller)
    regular = registration == "REGULAR"
    applied = {}
    for entry in bill.adjustments:
        applied[entry.adjustment.kind] = applied.get(entry.adjustment.kind, 0) + entry.amount_paise

    # Lines (C1 to C4 of the design, section 9).
    assert [entry.gross_paise for entry in bill.lines] == [entry.unit_price_paise * entry.quantity for entry in lines]
    assert sum(entry.gross_paise for entry in bill.lines) == bill.gross_paise
    assert (sum(entry.line_discount_paise for entry in bill.lines) == bill.line_discount_paise
            == applied.get("LINE_DISCOUNT", 0) + applied.get("COMPLIMENTARY", 0))
    assert (sum(entry.bill_discount_share_paise for entry in bill.lines) == bill.bill_discount_paise
            == applied.get("BILL_DISCOUNT", 0))
    assert all(entry.net_paise == entry.gross_paise - entry.line_discount_paise - entry.bill_discount_share_paise
               for entry in bill.lines)
    assert sum(entry.net_paise for entry in bill.lines) == bill.net_paise
    assert bill.net_paise == bill.gross_paise - bill.line_discount_paise - bill.bill_discount_paise
    # No share of the bill discount is more than its proportional share rounded up.
    before = [entry.gross_paise - entry.line_discount_paise for entry in bill.lines]
    if sum(before):
        assert all(entry.bill_discount_share_paise <= -(-bill.bill_discount_paise * value // sum(before))
                   for entry, value in zip(bill.lines, before))

    # Groups (C5 to C8).
    assert (sum(group.service_charge_share_paise for group in bill.groups) == bill.service_charge_paise
            == applied.get("SERVICE_CHARGE", 0))
    assert {(group.rate_bp, group.hsn_sac) for group in bill.groups} == {
        (entry.tax_rate_bp, entry.hsn_sac) for entry in bill.lines}
    for group in bill.groups:
        of_group = sum(entry.net_paise for entry in bill.lines
                       if (entry.tax_rate_bp, entry.hsn_sac) == (group.rate_bp, group.hsn_sac))
        assert group.base_paise == of_group + group.service_charge_share_paise
        half = group.rate_bp // 2
        if bill.prices_include_tax:
            assert group.cgst_paise == (2 * group.base_paise * half + 10000 + group.rate_bp) // (2 * (10000 + group.rate_bp))
            assert group.taxable_paise + 2 * group.cgst_paise == group.base_paise
        else:
            assert group.taxable_paise == group.base_paise
            assert group.cgst_paise == (2 * group.taxable_paise * half + 10000) // 20000
        assert group.cgst_paise == group.sgst_paise + group.utgst_paise
        assert (group.sgst_paise if utgst else group.utgst_paise) == 0
    for name in ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise"):
        assert sum(getattr(group, name) for group in bill.groups) == getattr(bill, name)

    # The bill.
    assert bill.cgst_paise == bill.sgst_paise + bill.utgst_paise
    assert bill.prices_include_tax == (inclusive and regular)
    if bill.prices_include_tax:
        assert bill.taxable_paise + 2 * bill.cgst_paise == bill.net_paise + bill.service_charge_paise
    else:
        assert bill.taxable_paise == bill.net_paise + bill.service_charge_paise
    if not regular:
        assert bill.cgst_paise == 0 and all(entry.tax_rate_bp == 0 for entry in bill.lines)
    assert bill.total_paise == bill.taxable_paise + 2 * bill.cgst_paise + bill.round_off_paise
    assert -49 <= bill.round_off_paise <= 50
    assert bill.total_paise % 100 == 0 if rounding else bill.round_off_paise == 0

    # Integers only, none negative except the round-off.
    amounts = [getattr(bill, name) for name in MONEY]
    amounts += [value for entry in bill.lines for value in (
        entry.gross_paise, entry.line_discount_paise, entry.bill_discount_share_paise, entry.net_paise,
        entry.complimentary_qty)]
    amounts += [value for group in bill.groups for value in (
        group.base_paise, group.service_charge_share_paise, group.taxable_paise, group.cgst_paise,
        group.sgst_paise, group.utgst_paise)]
    amounts += [entry.amount_paise for entry in bill.adjustments]
    assert all(type(value) is int for value in amounts)
    assert all(value >= 0 for value in amounts if value is not bill.round_off_paise) and bill.total_paise >= 0

    # The order the lines arrive in does not matter: they are taken in line_no order.
    shuffled = list(lines)
    random.Random(seed).shuffle(shuffled)
    assert compute(shuffled, list(reversed(adjustments)), settings, seller) == bill


@given(amount=st.integers(0, 10**12), weights=st.lists(st.integers(0, 10**9), min_size=1, max_size=60))
def test_allocation_always_adds_up_and_never_exceeds_the_ceiling(amount, weights):
    if sum(weights) == 0:
        amount = 0
    shares = allocate(amount, weights)
    assert sum(shares) == amount and all(type(share) is int and share >= 0 for share in shares)
    if amount:
        total = sum(weights)
        assert all(amount * weight // total <= share <= -(-amount * weight // total)
                   for share, weight in zip(shares, weights))
