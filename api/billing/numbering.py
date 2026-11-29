"""Document numbers: INV/2627/000001. Consecutive per outlet, document kind, financial year,
issuer and prefix; never skipped and never reused (CGST Rule 46(b): at most 16 characters of
letters, digits, hyphen and slash, unique for a financial year)."""
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction

from api.db import execute, one
from api.errors import DomainError

LAST_SERIAL = 999999


def fy_start_year(at, timezone_name):
    """The April-March financial year of an aware datetime, in the outlet's time zone: 2026 for
    1 April 2026 to 31 March 2027."""
    local = at.astimezone(ZoneInfo(timezone_name))
    return local.year if local.month >= 4 else local.year - 1


def format_number(prefix, fy, serial):
    """The same text as the SQL function format_document_number."""
    return f"{prefix}/{fy % 100:02d}{(fy + 1) % 100:02d}/{serial:06d}"


def allocate(tenant_id, outlet_id, doc_kind, fy, issuer_key, prefix):
    """Take the next number of a series. Call inside the issuing transaction, after the table and
    visit rows are locked: the series row stays locked until commit, so the increment and the
    document commit or roll back together. Returns (series_id, serial, number)."""
    key = [outlet_id, doc_kind, fy, issuer_key, prefix]
    try:
        with transaction.atomic():  # a savepoint: a refused insert must not end the caller's transaction
            execute("""INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT ON CONSTRAINT invoice_series_outlet_key DO NOTHING""", [tenant_id, *key])
    except IntegrityError as exc:
        # invoice_series_issuer_prefix_key: another outlet of the same GSTIN, or this outlet's
        # other document kind, already numbers with this prefix this year.
        raise DomainError("PREFIX_IN_USE", "This number prefix is already used under the same GSTIN this year. "
                          "Choose another prefix in Settings.", 409) from exc
    series = one("""SELECT id, next_serial FROM invoice_series
                    WHERE outlet_id = %s AND doc_kind = %s AND fy_start_year = %s AND issuer_key = %s AND prefix = %s
                    FOR UPDATE""", key)
    if series["next_serial"] > LAST_SERIAL:
        raise DomainError("SERIES_EXHAUSTED", "This number series is used up. Choose a new prefix in Settings.", 409)
    execute("UPDATE invoice_series SET next_serial = next_serial + 1 WHERE id = %s", [series["id"]])
    return series["id"], series["next_serial"], format_number(prefix, fy, series["next_serial"])


def peek(outlet_id, doc_kind, fy, issuer_key, prefix):
    """The number the next document would take. For display only: nothing is reserved."""
    series = one("""SELECT next_serial FROM invoice_series
                    WHERE outlet_id = %s AND doc_kind = %s AND fy_start_year = %s AND issuer_key = %s AND prefix = %s""",
                 [outlet_id, doc_kind, fy, issuer_key, prefix])
    return format_number(prefix, fy, series["next_serial"] if series else 1)
