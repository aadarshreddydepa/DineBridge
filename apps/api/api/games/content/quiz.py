"""Curated trivia and deterministic quantitative questions, shared by every quiz."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from random import Random

CATEGORIES = ("food", "india", "world", "animals", "sport", "science")
LEVELS = (1, 2, 3)
ROUNDS = 7


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    options: tuple[str, str, str, str]
    answer: int
    category: str
    level: int

    def for_engine(self):
        return {"text": self.text, "options": list(self.options), "answer": self.answer}


def _numeric_questions():
    # Unit conversions have uniquely calculable answers and give the bank a long replay life.
    units = (
        ("litres", "millilitres", 1000, "volume"),
        ("kilograms", "grams", 1000, "mass"),
        ("metres", "centimetres", 100, "length"),
        ("kilometres", "metres", 1000, "distance"),
        ("minutes", "seconds", 60, "time"),
        ("hours", "minutes", 60, "duration"),
    )
    for source, target, multiplier, kind in units:
        for value in range(2, 42):
            correct = value * multiplier
            options = tuple(str(count) for count in (correct, correct - multiplier, correct + multiplier, correct * 10))
            yield Question(f"unit-{kind}-{value}", f"How many {target} are in {value} {source}?", options, 0,
                           "science", 1 + (value - 2) // 14)


@lru_cache(maxsize=1)
def bank():
    content = json.loads(Path(__file__).with_name("quiz_en.json").read_text(encoding="utf-8"))
    curated = [
        Question(f"{category}-{index}", row[0], tuple(row[1:5]), 0, category, row[5])
        for category, rows in content.items()
        for index, row in enumerate(rows, 1)
    ]
    return (*curated, *_numeric_questions())


def pick(seen, seed, count=ROUNDS):
    """Use a mixture of difficulties and categories, exhausting unseen questions first."""
    if not 1 <= count <= len(bank()):
        raise ValueError("Invalid quiz length")
    available = [question for question in bank() if question.id not in seen]
    if len(available) < count:
        available = list(bank())
    rng = Random(int(seed, 16))
    rng.shuffle(available)
    by_level = defaultdict(list)
    for question in available:
        by_level[question.level].append(question)
    picks = []
    category_count = defaultdict(int)
    for i in range(count):
        # In a seven-round quiz: three easy, three medium and one hard.
        level = 1 if i < 3 else 2 if i < 6 else 3
        candidates = by_level[level] or available
        selected = min(candidates, key=lambda question: category_count[question.category])
        available.remove(selected)
        by_level[selected.level].remove(selected)
        category_count[selected.category] += 1
        picks.append(selected)
    return picks
