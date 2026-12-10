"""Games are structurally apart from ordering: what the package imports, and what it may name."""
import ast
from pathlib import Path

GAMES = Path(__file__).resolve().parent.parent / "api" / "games"
PURE = {"engines/pairs.py", "engines/four.py", "engines/quiz.py", "content/quiz.py", "engines/__init__.py", "players.py", "match.py", "clock.py", "content/words.py",
        "content/__init__.py"}
# What the package may take from the rest of the API. From api.services: the visit binding for
# everyone, and the audit and event writers for the staff settings module alone.
ALLOWED = {"api.db", "api.errors", "api.security", "api.security.context", "api.security.policy", "api.services"}
SERVICES = {"config.py": {"guest_visit"}, "staff_views.py": {"audit", "append_event"}}
ORDERING = ("domain_event", "outlet_event_mutex", "order_line", "orders", "service_request", "delivery_task",
            "closure_record", "line_progress_event", "outbox", "append_event", "emit(", "table_snapshot",
            "order_snapshot", "FOR UPDATE")


def modules():
    return {str(path.relative_to(GAMES)): path for path in sorted(GAMES.rglob("*.py"))}


def imports(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module or "")
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found


def test_the_rules_are_pure():
    """Engines, the match rules and the nickname filter import no Django and nothing of the API
    outside the games package: they can be tested, and reasoned about, with no server at all."""
    for name in PURE:
        for imported in imports(ast.parse(modules()[name].read_text())):
            root = imported.split(".")[0]
            assert root not in ("django", "rest_framework", "redis", "psycopg"), (name, imported)
            assert root != "api" or imported.startswith("api.games"), (name, imported)


def test_the_games_package_uses_nothing_of_ordering():
    assert len(modules()) >= 12
    for name, path in modules().items():
        source = path.read_text()
        tree = ast.parse(source)
        outside = {imported for imported in imports(tree) if imported.startswith("api") and not imported.startswith("api.games")
                   and imported != "api"}
        modules_used = {imported for imported in outside if imported in ALLOWED or imported.rsplit(".", 1)[0] in ALLOWED}
        assert outside == modules_used, (name, outside - modules_used)
        for forbidden in ("api.streams", "api.staff", "api.dispatch", "api.visits", "api.lines", "api.outbox", "api.views"):
            assert not any(imported == forbidden or imported.startswith(forbidden + ".") for imported in imports(tree)), (name, forbidden)
        # Which names of api.services are touched, wherever it is imported.
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name) and node.value.id == "services"}
        used |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == "api.services"
                 for alias in node.names}
        assert used <= SERVICES.get(name, set()), (name, used)
        if name != "staff_views.py":
            code = "\n".join(line.split("#")[0] for line in source.splitlines())    # comments may name what is avoided
            docstrings = [ast.get_docstring(node) or "" for node in ast.walk(tree)
                          if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            for text in docstrings:
                code = code.replace(text, "")
            for word in ORDERING:
                assert word not in code, (name, word)


def test_the_ordering_stream_does_not_know_about_games():
    api = GAMES.parent
    for name in ("streams.py", "services.py", "staff.py", "dispatch.py", "visits.py", "outbox.py", "lines.py"):
        assert "games" not in (api / name).read_text(), name
