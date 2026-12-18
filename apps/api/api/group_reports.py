"""Combine dated outlet reports for a tenant-wide owner in one database snapshot."""

from api import operating_reports, tax_report
from api.db import all_rows


def _outlets(report_query):
    return f"""
        SELECT scope_outlet.id AS outlet_id, scope_outlet.name AS outlet_name, facts.*
        FROM outlet scope_outlet LEFT JOIN LATERAL (
            {report_query.replace("%(outlet)s", "scope_outlet.id")}
        ) facts ON true
        WHERE scope_outlet.tenant_id = %(tenant)s
    """


def _group_rows(query, parameters, keys, fields, *, by_kind=False):
    """Group by the report dimensions or by outlet, retaining inactive outlets with historical data."""
    dimensions = ", ".join(keys)
    outlet_dimensions = "outlet_id, outlet_name, kind" if by_kind else "outlet_id, outlet_name"
    measurements = ", ".join(f"coalesce(sum({field}), 0) AS {field}" for field in fields)
    summary = f"""
        WITH facts AS ({_outlets(query)})
        SELECT outlet_id, outlet_name, {dimensions}, {measurements}
        FROM facts
        GROUP BY GROUPING SETS (({dimensions}), ({outlet_dimensions}))
        HAVING grouping(outlet_id) = 0 OR count({keys[0]}) > 0
        ORDER BY outlet_name NULLS FIRST, outlet_id, {dimensions}
    """
    rows, outlet_rows = [], []
    for raw in all_rows(summary, parameters):
        row = {**raw, **{field: int(raw[field]) for field in fields}}
        if row["outlet_id"] is None:
            rows.append({key: row[key] for key in (*keys, *fields)})
        else:
            outlet_rows.append(row)
    return rows, outlet_rows


def _totals(rows, fields):
    return {field: sum(row[field] for row in rows) for field in fields}


def _outlet_fields(row, fields):
    return {key: row[key] for key in ("outlet_id", "outlet_name", *fields)}


def sales(query, fields, parameters):
    rows, outlet_rows = _group_rows(query, parameters, ("period",), fields)
    return {"rows": rows, "totals": _totals(rows, fields), "outlets": [_outlet_fields(row, fields) for row in outlet_rows]}


def items(parameters):
    keys = ("variant_id", "category", "item_name", "variant_name")
    fields = operating_reports.ITEM_VALUES
    rows, outlet_rows = _group_rows(operating_reports.ITEMS, parameters, keys, fields)
    rows.sort(key=lambda row: (-row["billed_units"], -row["net_paise"], row["item_name"], row["variant_name"]))
    return {
        "rows": [{**row, "offering_id": row["variant_id"]} for row in rows],
        "outlets": [_outlet_fields(row, fields) for row in outlet_rows],
        "totals": _totals(rows, fields),
    }


def _payment_totals(row):
    amount = row["amount_paise"]
    return {"collected_paise": amount if row["kind"] != "TIP" else 0,
            "tips_paise": amount if row["kind"] == "TIP" else 0}


def payments(query, parameters):
    rows, outlet_rows = _group_rows(query, parameters, ("method", "kind"), ("entries", "amount_paise"), by_kind=True)
    fields = ("collected_paise", "tips_paise")
    by_outlet = {}
    for row in outlet_rows:
        payments = _payment_totals(row)
        outlet = by_outlet.setdefault(row["outlet_id"], {**_outlet_fields(row, ()), **dict.fromkeys(fields, 0)})
        for field in fields:
            outlet[field] += payments[field]
    return {"rows": rows, "outlets": list(by_outlet.values()), "totals": _totals([_payment_totals(row) for row in rows], fields)}


def tax(parameters):
    query = _outlets(tax_report.QUERY)
    group = {"BILL": dict.fromkeys(tax_report.TOTAL_FIELDS, 0), "CREDIT_NOTE": dict.fromkeys(tax_report.TOTAL_FIELDS, 0)}
    breakdown, outlets, documents = {}, [], []
    keys = tax_report.GROUP_FIELDS[:4]
    for outlet in all_rows(f"{query} ORDER BY scope_outlet.name, scope_outlet.id", parameters):
        outlet_report = tax_report.with_totals({
            "rows": outlet["rows"], "tax_totals": outlet["tax_totals"], "documents": outlet["documents"],
        })
        outlets.append({**_outlet_fields(outlet, ()), **outlet_report["totals"]})
        documents.extend({**number, "outlet_name": outlet["outlet_name"]} for number in outlet_report["documents"])
        for kind, fields in outlet_report["tax_totals"].items():
            for field, value in fields.items():
                group[kind][field] += value
        for row in outlet_report["rows"]:
            key = tuple(row[field] for field in keys)
            entry = breakdown.setdefault(key, {**dict(zip(keys, key)), **dict.fromkeys(tax_report.MONEY_FIELDS, 0)})
            for field in tax_report.MONEY_FIELDS:
                entry[field] += row[field]
    return tax_report.with_totals({
        "rows": [breakdown[key] for key in sorted(breakdown, key=lambda key: (key[0], key[1], key[2] or 0, key[3] or ""))],
        "documents": documents, "tax_totals": group, "outlets": outlets,
    })
