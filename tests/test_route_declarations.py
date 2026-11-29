from django.urls import get_resolver


def test_every_route_declares_how_it_is_protected():
    patterns = [pattern for pattern in get_resolver().url_patterns
                if not str(pattern.pattern).startswith("^uploads/")]  # DEBUG-only static file serving
    assert len(patterns) >= 40
    undeclared = [str(pattern.pattern) for pattern in patterns
                  if getattr(pattern.callback, "route_kind", None) not in {"staff", "guest", "public"}]
    assert undeclared == []
