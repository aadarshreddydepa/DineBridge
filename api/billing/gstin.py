"""GSTIN checks for form errors. The database repeats them (gstin_valid, migration 021).

A GSTIN is 15 characters: state code (2), PAN (10), entity number (1), 'Z', check character.
The check character is "Luhn mod 36" over the first 14. It proves a number is well formed,
not that the registration is active.
"""
import re

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SELLER = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
# UIN and other special registrations do not follow the seller pattern.
BUYER = re.compile(r"[0-9]{2}[0-9A-Z]{13}")
PAN = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")


def check_char(first14):
    """The 15th character for the first 14 of a GSTIN (upper-case letters and digits)."""
    total = 0
    for position, char in enumerate(first14[:14], start=1):
        product = ALPHABET.index(char) * (2 if position % 2 == 0 else 1)
        total += product // 36 + product % 36
    return ALPHABET[(36 - total % 36) % 36]


def valid_seller(gstin):
    return bool(SELLER.fullmatch(gstin or "")) and gstin[14] == check_char(gstin)


def valid_buyer(gstin):
    return bool(BUYER.fullmatch(gstin or "")) and gstin[14] == check_char(gstin)


def seller_problems(gstin, state_code, pan=None):
    """What is wrong with a seller's GSTIN, as field errors for the legal-profile form. [] if fine."""
    if not SELLER.fullmatch(gstin or ""):
        return ["A GSTIN has 15 characters: 2 digits, the 10-character PAN, an entity character, Z and a check character."]
    problems = []
    if gstin[14] != check_char(gstin):
        problems.append("This GSTIN's check character does not match. Check it for a typing mistake.")
    if state_code and gstin[:2] != state_code:
        problems.append("The first two digits of the GSTIN must be the state code of the outlet's address.")
    if pan and gstin[2:12] != pan:
        problems.append("Characters 3 to 12 of the GSTIN must be the PAN.")
    return problems
