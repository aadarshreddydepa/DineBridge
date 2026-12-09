"""Players' nicknames: generated ones, and the rules and filter for one a guest types.

A nickname is the only text one guest's phone can put on another's. Pure: no Django, no I/O
beyond reading the blocklist file once.
"""
import re
import secrets
import unicodedata
from functools import cache
from pathlib import Path

from api.games.content.words import ANIMALS, FOODS

MIN_LENGTH, MAX_LENGTH, MAX_DIGITS = 2, 12, 2
ROLE_WORDS = frozenset({"waiter", "manager", "staff", "admin", "owner", "kitchen", "cashier", "dinebridge"})
BLOCKLIST = Path(__file__).parent / "content" / "blocklist.txt"

# Characters often typed in place of a letter. NFKC has already turned full-width, circled and
# mathematical letters into plain ones; these are the look-alikes it leaves.
_LOOKALIKES = str.maketrans({
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "9": "g",
    "@": "a", "$": "s", "!": "i", "|": "i", "+": "t", "€": "e", "£": "l",
    # Cyrillic
    "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t",
    "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "һ": "h", "ё": "e", "ї": "i",
    # Greek
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x", "ς": "s", "σ": "o",
    "ı": "i", "ł": "l", "ø": "o", "đ": "d", "ß": "ss",
})
_REPEATS = re.compile(r"(.)\1+")


class Rejected(Exception):
    """The nickname is not allowed. The reason is not told to the guest."""


def new_player_id():
    """16 random URL-safe characters. The browser_access ID itself is never sent to a client."""
    return secrets.token_urlsafe(12)


def fold(text):
    """The text as the filter compares it: NFKC, lower case, Latin accents stripped, look-alike
    digits, symbols and Cyrillic or Greek letters mapped to the Latin letters they imitate."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(char for char in unicodedata.normalize("NFD", text) if not "̀" <= char <= "ͯ")
    return unicodedata.normalize("NFC", text.translate(_LOOKALIKES))


def _words(text):
    """The folded text's runs of letters. A combining mark (the vowel signs of Indian scripts) is
    part of its letter; anything else separates words."""
    return "".join(char if unicodedata.category(char)[0] in "LM" else " " for char in fold(text)).split()


def _squash(word):
    return _REPEATS.sub(r"\1", word)


def key(name):
    """Two nicknames with the same key are the same name at a table."""
    return "".join(_words(name))


@cache
def _blocklist():
    anywhere, whole = set(), set()
    for line in BLOCKLIST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        term = "".join(_words(line.lstrip("*")))
        # A term of several words can only be looked for across the whole name.
        (anywhere if line.startswith("*") or " " in line else whole).add(term)
    return frozenset(_squash(term) for term in anywhere), frozenset(whole)


def _is(word, terms):
    """Whether word is one of the terms, or one of them with letters repeated ("asss" is "ass";
    "as" is not)."""
    return word in terms or any(len(word) >= len(term) and _squash(word) == _squash(term) for term in terms)


def blocked(text):
    """Whether the text contains a blocklisted or staff-role word, however it is disguised."""
    words = _words(text)
    joined = "".join(words)
    anywhere, whole = _blocklist()
    squashed = _squash(joined)
    if any(term in squashed for term in anywhere):
        return True
    # The whole name too: "a s s" is three words that are none of them a term.
    return any(_is(word, whole) or _is(word, ROLE_WORDS) for word in [*words, joined])


def clean(raw):
    """The nickname as it will be shown, or Rejected. 2 to 12 characters after NFKC; letters of
    any script, spaces and at most two digits; nothing on the blocklist."""
    if not isinstance(raw, str) or len(raw) > 200:
        raise Rejected()
    # Format characters (zero-width joiners, direction marks) are invisible: drop them.
    text = "".join(char for char in unicodedata.normalize("NFKC", raw) if unicodedata.category(char) != "Cf")
    name = " ".join(text.split())
    if not MIN_LENGTH <= len(name) <= MAX_LENGTH:
        raise Rejected()
    digits = 0
    for char in name:
        category = unicodedata.category(char)
        if category == "Nd":
            digits += 1
        elif char != " " and category[0] not in "LM":
            raise Rejected()
    if digits > MAX_DIGITS or not any(unicodedata.category(char)[0] == "L" for char in name):
        raise Rejected()   # three digits could be part of a phone number
    if blocked(name):
        raise Rejected()
    return name


def generate(taken=()):
    """A two-word nickname ("Mango Tiger") whose key is not in `taken`."""
    taken = set(taken)
    for _ in range(200):
        name = f"{secrets.choice(FOODS)} {secrets.choice(ANIMALS)}"
        if key(name) not in taken:
            return name
    raise RuntimeError("no free generated nickname")   # 1600 names, at most a dozen players a table
