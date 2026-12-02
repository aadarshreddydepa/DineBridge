"""Bill arithmetic. One function, compute(), for the staff preview, the guest view and the issue.

Every amount is a Python int of paise; this module contains no float and no Decimal, and it reads
nothing: callers hand it the lines, the visit's adjustments, two settings and the seller.

The steps (the numbers are the ones in the design, section 2):
  1   line gross              g = unit price * billable units
  2a  complimentary units     comp = unit price * units given free
  2b  line discount           on what is left of the line
  3   bill discount           on the sum of the lines, shared out by largest remainder
  4   service charge          on the net, shared out over the rate groups by largest remainder
  5-6 tax per rate group      each half (CGST, SGST or UTGST) rounded half-up to the paisa
  7-8 bill sums, round-off    the total rounded half-up to the rupee when the outlet asks for it
"""
from dataclasses import dataclass

CALC_VERSION = 1
KINDS = ("BILL_DISCOUNT", "LINE_DISCOUNT", "COMPLIMENTARY", "SERVICE_CHARGE")


def _int(value, name):
    # bool is an int in Python; a float that happens to be whole is still a float.
    if type(value) is not int:
        raise TypeError(f"{name} must be an int of paise or units, not {type(value).__name__}")
    return value


def rhu(a, b):
    """a / b rounded half-up, for a >= 0 and b > 0, in integer arithmetic."""
    if _int(a, "a") < 0 or _int(b, "b") <= 0:
        raise ValueError("rhu needs a >= 0 and b > 0")
    return (2 * a + b) // (2 * b)


def allocate(amount, weights):
    """Spread amount over weights by largest remainder. The shares add up to amount exactly, and
    none is more than its proportional share rounded up. Ties go to the lower index."""
    _int(amount, "amount")
    total = sum(_int(weight, "weight") for weight in weights)
    if amount < 0 or any(weight < 0 for weight in weights):
        raise ValueError("allocate needs a non-negative amount and non-negative weights")
    if amount == 0:
        return [0] * len(weights)
    if total == 0:
        raise ValueError("nothing to allocate over")
    shares = [amount * weight // total for weight in weights]
    leftover = amount - sum(shares)
    by_remainder = sorted(range(len(weights)), key=lambda index: (-(amount * weights[index] % total), index))
    for index in by_remainder[:leftover]:
        shares[index] += 1
    return shares


@dataclass(frozen=True)
class Line:
    """One order line with billable units. key identifies it to the caller (the order_line ID)."""
    line_no: int
    key: object
    unit_price_paise: int
    quantity: int      # units ordered minus units cancelled; at least 1
    rate_bp: int       # the tax category's total GST rate, in basis points
    hsn_sac: str


@dataclass(frozen=True)
class Adjustment:
    """One active visit_adjustment. line_key is the Line.key of a line kind, else None."""
    kind: str
    line_key: object = None
    method: str | None = None      # PERCENT or FIXED, for the two discounts
    value_bp: int | None = None
    value_paise: int | None = None
    units: int | None = None       # COMPLIMENTARY
    ref: object = None             # the caller's own handle (the visit_adjustment ID)


@dataclass(frozen=True)
class Settings:
    prices_include_tax: bool
    round_to_rupee: bool


@dataclass(frozen=True)
class Seller:
    registration_type: str         # REGULAR, COMPOSITION or UNREGISTERED
    uses_utgst: bool


@dataclass(frozen=True)
class LineFigures:
    line_no: int
    key: object
    unit_price_paise: int
    quantity: int
    complimentary_qty: int
    tax_rate_bp: int               # the effective rate: 0 unless the seller is REGULAR
    hsn_sac: str
    gross_paise: int
    line_discount_paise: int       # complimentary value plus line discount
    bill_discount_share_paise: int
    net_paise: int


@dataclass(frozen=True)
class GroupFigures:
    rate_bp: int
    hsn_sac: str
    base_paise: int
    service_charge_share_paise: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    utgst_paise: int


@dataclass(frozen=True)
class AppliedAdjustment:
    adjustment: Adjustment
    amount_paise: int


@dataclass(frozen=True)
class BillFigures:
    calc_version: int
    prices_include_tax: bool       # as applied: always False for a seller that is not REGULAR
    round_to_rupee: bool
    lines: tuple
    groups: tuple
    adjustments: tuple
    gross_paise: int
    line_discount_paise: int
    bill_discount_paise: int
    net_paise: int
    service_charge_paise: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    utgst_paise: int
    round_off_paise: int
    total_paise: int


def _discount(base, adjustment):
    """A PERCENT or FIXED discount on base paise, never more than base."""
    if adjustment.method == "PERCENT":
        if not 1 <= _int(adjustment.value_bp, "value_bp") <= 10000:
            raise ValueError("a percent discount is 1 to 10000 basis points")
        return rhu(base * adjustment.value_bp, 10000)
    if adjustment.method == "FIXED":
        if _int(adjustment.value_paise, "value_paise") < 1:
            raise ValueError("a fixed discount is at least one paisa")
        return min(adjustment.value_paise, base)
    raise ValueError(f"unknown discount method {adjustment.method!r}")


def _one(adjustments, kind, line_key=None):
    found = [entry for entry in adjustments if entry.kind == kind and entry.line_key == line_key]
    if len(found) > 1:
        raise ValueError(f"more than one {kind} for the same target")
    return found[0] if found else None


def compute(lines, adjustments, settings, seller):
    """The figures of a bill. lines: Line objects with quantity >= 1, any order (they are taken in
    line_no order). adjustments: the visit's active Adjustment objects. Raises ValueError on input
    that the database constraints would never let through, TypeError on a non-int amount."""
    lines = sorted(lines, key=lambda line: line.line_no)
    if not lines:
        raise ValueError("a bill needs at least one line")
    if len({line.line_no for line in lines}) != len(lines) or len({line.key for line in lines}) != len(lines):
        raise ValueError("line numbers and keys must be unique")
    regular = seller.registration_type == "REGULAR"
    inclusive = bool(settings.prices_include_tax) and regular
    keys = {line.key for line in lines}
    for entry in adjustments:
        if entry.kind not in KINDS:
            raise ValueError(f"unknown adjustment kind {entry.kind!r}")
        if (entry.kind in ("LINE_DISCOUNT", "COMPLIMENTARY")) != (entry.line_key is not None):
            raise ValueError(f"{entry.kind} has the wrong target")
    # An adjustment of a line that is no longer billable (every unit cancelled) applies to nothing.
    adjustments = [entry for entry in adjustments if entry.line_key is None or entry.line_key in keys]
    applied = []

    # Steps 1 and 2: each line by itself.
    after, staged = [], []
    for line in lines:
        price, quantity = _int(line.unit_price_paise, "unit_price_paise"), _int(line.quantity, "quantity")
        rate = _int(line.rate_bp, "rate_bp")
        if price < 0 or quantity < 1 or rate < 0 or rate % 2:
            raise ValueError("a line needs a price >= 0, a quantity >= 1 and an even rate >= 0")
        gross = price * quantity
        free = _one(adjustments, "COMPLIMENTARY", line.key)
        free_units = min(_int(free.units, "units"), quantity) if free else 0
        if free and free.units < 1:
            raise ValueError("complimentary units start at 1")
        comp = price * free_units
        if free:
            applied.append(AppliedAdjustment(free, comp))
        discount = _one(adjustments, "LINE_DISCOUNT", line.key)
        off = _discount(gross - comp, discount) if discount else 0
        if discount:
            applied.append(AppliedAdjustment(discount, off))
        after.append(gross - comp - off)
        staged.append((line, gross, free_units, comp + off, rate if regular else 0))

    # Step 3: the bill discount, shared out over the lines.
    subtotal = sum(after)
    bill_discount = _one(adjustments, "BILL_DISCOUNT")
    discount_total = _discount(subtotal, bill_discount) if bill_discount else 0
    if bill_discount:
        applied.append(AppliedAdjustment(bill_discount, discount_total))
    shares = allocate(discount_total, after)
    line_figures = tuple(
        LineFigures(line.line_no, line.key, line.unit_price_paise, line.quantity, free_units, rate, line.hsn_sac,
                    gross, line_off, share, value - share)
        for (line, gross, free_units, line_off, rate), value, share in zip(staged, after, shares))
    net = sum(line.net_paise for line in line_figures)

    # Step 4: the service charge, shared out over the rate groups.
    charge = _one(adjustments, "SERVICE_CHARGE")
    if charge and not 1 <= _int(charge.value_bp, "value_bp") <= 2000:
        raise ValueError("a service charge is 1 to 2000 basis points")
    service_charge = rhu(net * charge.value_bp, 10000) if charge else 0
    if charge:
        applied.append(AppliedAdjustment(charge, service_charge))
    group_keys = sorted({(line.tax_rate_bp, line.hsn_sac) for line in line_figures})
    group_net = [sum(line.net_paise for line in line_figures if (line.tax_rate_bp, line.hsn_sac) == key)
                 for key in group_keys]
    charge_shares = allocate(service_charge, group_net)

    # Steps 5 and 6: tax per rate group, each half rounded by itself.
    groups = []
    for (rate, hsn_sac), lines_net, charge_share in zip(group_keys, group_net, charge_shares):
        base = lines_net + charge_share
        half = rate // 2
        if inclusive:
            tax = rhu(base * half, 10000 + rate)
            taxable = base - 2 * tax
        else:
            taxable = base
            tax = rhu(taxable * half, 10000)
        groups.append(GroupFigures(rate, hsn_sac, base, charge_share, taxable, tax,
                                   0 if seller.uses_utgst else tax, tax if seller.uses_utgst else 0))

    # Steps 7 and 8.
    taxable = sum(group.taxable_paise for group in groups)
    cgst = sum(group.cgst_paise for group in groups)
    before_rounding = taxable + 2 * cgst
    total = (before_rounding + 50) // 100 * 100 if settings.round_to_rupee else before_rounding
    return BillFigures(
        calc_version=CALC_VERSION, prices_include_tax=inclusive, round_to_rupee=bool(settings.round_to_rupee),
        lines=line_figures, groups=tuple(groups), adjustments=tuple(applied),
        gross_paise=sum(line.gross_paise for line in line_figures),
        line_discount_paise=sum(line.line_discount_paise for line in line_figures),
        bill_discount_paise=discount_total, net_paise=net, service_charge_paise=service_charge,
        taxable_paise=taxable, cgst_paise=cgst,
        sgst_paise=sum(group.sgst_paise for group in groups), utgst_paise=sum(group.utgst_paise for group in groups),
        round_off_paise=total - before_rounding, total_paise=total)
