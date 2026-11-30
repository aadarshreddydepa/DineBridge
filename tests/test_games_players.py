"""Nicknames: the only text one guest's phone can put on another's."""
import re

import pytest

from api.games import players
from api.games.content.words import ANIMALS, FOODS, TEAMS
from api.games.players import Rejected, blocked, clean, fold, generate, key


def terms():
    return [line.strip().lstrip("*") for line in players.BLOCKLIST.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def refused(name):
    try:
        clean(name)
    except Rejected:
        return True
    return False


@pytest.mark.parametrize("name, shown", [
    ("Ravi", "Ravi"), ("  Mango   Tiger ", "Mango Tiger"), ("Anu 7", "Anu 7"), ("Zoë", "Zoë"), ("R2D2", "R2D2"),
    ("राम", "राम"), ("సీత", "సీత"), ("முருகன்", "முருகன்"), ("ಕಿರಣ್", "ಕಿರಣ್"), ("അനു", "അനു"), ("李雷", "李雷"),
    ("Ravi\n", "Ravi"), ("Ab   ", "Ab"),
    ("Ｒａｖｉ", "Ravi"),                      # full-width letters are normalised (NFKC)
    ("Ra​vi", "Ravi"),                    # a zero-width space is dropped, not kept invisible
])
def test_ordinary_names_in_any_script_are_accepted(name, shown):
    assert clean(name) == shown


@pytest.mark.parametrize("name", [
    "", " ", "A", "A" * 13, "A" + " " * 3, "Ravi!", "a_b", "x@y", "http://a", "a.b", "<b>hi</b>", "Ravi😀", "😀😀",
    "98765", "A123", "call 987", "1 2 3", "12", "٣٤٥", "a\tb\x00", None, 42, ["Ravi"], "x" * 500,
])
def test_names_outside_the_rules_are_refused(name):
    assert refused(name)


def test_three_digits_are_refused_however_they_are_written():
    assert not refused("Ravi 12") and refused("Ravi 123") and refused("R1a2v3") and refused("Ravi １２３")


def test_every_blocklist_entry_is_refused_plain_and_disguised():
    assert len(terms()) > 120
    swaps = str.maketrans({"a": "4", "e": "3", "i": "1", "o": "0", "s": "5"})
    for term in terms():
        assert blocked(term), term
        assert blocked(term.upper()), term
        assert blocked(f"x {term} y") or blocked(f"{term}"), term
        assert blocked(" ".join(term.replace(" ", ""))), term                     # s p a c e d  o u t
        assert blocked(re.sub(r"(\w)", r"\1\1", term, count=1)), term             # a letter repeated
        assert blocked(term[0] + term[1] * 4 + term[2:]), term
        assert blocked(term.translate(swaps)), term                               # digits for letters
        if len(term) <= 12 and term.isascii():
            assert refused(term) and refused(term.title()), term


@pytest.mark.parametrize("name", [
    "sh1t", "SHIT", "Sh It", "shiiit", "s h i t", "ѕһіт", "ｓｈｉｔ", "śhít", "5h1t", "Fuuuck", "fu ck", "xfuckx",
    "FuCk", "fuc k", "a55", "A S S", "Asss", "b1tch", "ch00t", "chutiyaa", "ChUtIyA", "mc", "B C",
    "waiter", "Manager", "STAFF", "adm1n", "Dine Bridge", "the waiter", "st4ff", "ｍａｎａｇｅｒ", "mаnаger",   # Cyrillic а
    "рorn", "ρorn",                                                                                      # Cyrillic р, Greek ρ
])
def test_evasions_are_caught(name):
    assert refused(name), name


@pytest.mark.parametrize("name", [
    "Harshit", "Akshit", "Dikshita", "Lakshmi", "Shashank", "Hassan", "Gandhi", "Sandeep", "Randeep", "Chandni",
    "Pushpa", "Sukhdeep", "Vikas", "Shital", "Ashish", "Kuttan", "Kamini", "Sharandeep", "Analia", "Cassandra",
    "Dickens", "Titus", "Essex", "Assam", "Bass", "Classy", "Grape", "Drape", "Skilled",
    "Mumbai Raja", "Anand", "Priya K", "Mohd Arif", "Subbu", "Chotu", "Guddu", "Pinky", "Bunty", "Dolly",
    "Venkat", "Lokesh", "Sai Teja", "Nandini", "Karthik", "Tamil Selvi", "Jyothi", "Babu", "Amma", "Thatha",
    "As", "Se", "Bcd", "Mango Tiger", "Spicy Panda", "Poori", "Patti", "Sule", "Sunni", "Munda", "Rand",
])
def test_ordinary_names_that_resemble_a_term_are_not_refused(name):
    assert clean(name) == name


def test_fold_and_key():
    assert fold("ＳＨ１Ｔ") == "shit" and fold("Ça Va") == "ca va" and fold("ß") == "ss"
    assert key("Mango Tiger") == key("mango  TIGER") == key("MangoTiger") == key("Ｍango Tigеr")   # Cyrillic е
    assert key("Ravi") != key("Rabi")
    # Marks of Indian scripts are letters' parts, not accents: they are kept.
    assert fold("किरण") == "किरण" and key("సీత") != key("సత")


def test_generated_names_are_reviewed_words_unique_at_a_table():
    assert (len(FOODS), len(ANIMALS), len(TEAMS)) == (40, 40, 24)
    assert len(set(FOODS)) == 40 and len(set(ANIMALS)) == 40 and len(set(TEAMS)) == 24
    for word in [*FOODS, *ANIMALS, *TEAMS]:
        assert not blocked(word), word
    for food in FOODS:
        for animal in ANIMALS:
            assert not blocked(f"{food} {animal}"), (food, animal)
    taken = set()
    for _ in range(300):
        name = generate(taken)
        assert key(name) not in taken and re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", name)
        taken.add(key(name))


def test_a_player_id_is_sixteen_url_safe_characters():
    ids = {players.new_player_id() for _ in range(200)}
    assert len(ids) == 200 and all(re.fullmatch(r"[A-Za-z0-9_-]{16}", each) for each in ids)
