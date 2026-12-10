"""GSTIN checks: the Python used for form errors and the SQL used by table constraints agree."""
import random

from api.billing import gstin
from api.db import all_rows, one
from tests.factory import set_ctx

KNOWN_GOOD = ["27AAPFU0939F1ZV",   # the sample every public validator publishes
              "29ABCDE1234F1ZW", "04AABCU9603R1ZV", "33AAACB7890K2ZE"]


def test_known_numbers_pass_and_every_single_character_change_fails():
    for number in KNOWN_GOOD:
        assert gstin.valid_seller(number) and gstin.valid_buyer(number), number
        for position in range(15):
            for char in gstin.ALPHABET:
                if char != number[position]:
                    changed = number[:position] + char + number[position + 1:]
                    assert not gstin.valid_seller(changed), changed
                    assert not gstin.valid_buyer(changed), changed


def test_malformed_values_are_refused_without_an_error():
    for value in ("", None, "27AAPFU0939F1Z", "27AAPFU0939F1ZVX", "27aapfu0939f1zv", "27AAPFU0939F1ZV ",
                  "२७AAPFU0939F1ZV", "27AAPFU0939F0ZV"):
        assert gstin.valid_seller(value) is False, value
        assert gstin.valid_buyer(value) is False, value


def test_a_buyer_number_may_be_a_special_registration_but_a_seller_number_may_not():
    uin = "0717USA00041UN"  # a UIN-style body: digits where a seller has letters
    number = uin + gstin.check_char(uin)
    assert gstin.valid_buyer(number) and not gstin.valid_seller(number)


def test_seller_problems_name_the_state_and_the_pan():
    assert gstin.seller_problems("29ABCDE1234F1ZW", "29", "ABCDE1234F") == []
    assert gstin.seller_problems("29ABCDE1234F1ZW", "29") == []
    assert len(gstin.seller_problems("29ABCDE1234F1ZW", "27")) == 1
    assert "state code" in gstin.seller_problems("29ABCDE1234F1ZW", "27")[0]
    assert "PAN" in gstin.seller_problems("29ABCDE1234F1ZW", "29", "ABCDE1234G")[0]
    assert "check character" in gstin.seller_problems("29ABCDE1234F1ZX", "29")[0]
    assert "15 characters" in gstin.seller_problems("29ABCDE", "29")[0]


def test_sql_and_python_agree_on_generated_strings():
    rng = random.Random(4)
    bodies = ["".join(rng.choice(gstin.ALPHABET) for _ in range(14)) for _ in range(300)]
    for body in bodies:
        assert one("SELECT gstin_check_char(%s) AS c", [body])["c"] == gstin.check_char(body), body
    candidates = KNOWN_GOOD + [body + rng.choice(gstin.ALPHABET) for body in bodies] + [
        number[:14] + "0" for number in KNOWN_GOOD]
    for candidate in candidates:
        assert one("SELECT gstin_valid(%s) AS ok", [candidate])["ok"] is gstin.valid_seller(candidate), candidate


def test_the_state_list_is_seeded_with_the_union_territories_that_charge_utgst():
    set_ctx()  # reference data needs no tenant
    states = {row["code"]: row for row in all_rows("SELECT code, name, uses_utgst FROM gst_state")}
    assert len(states) == 36
    assert {code for code, row in states.items() if row["uses_utgst"]} == {"04", "26", "31", "35", "38"}
    assert states["07"]["name"] == "Delhi" and states["29"]["name"] == "Karnataka"
    assert "25" not in states and "28" not in states  # retired codes
