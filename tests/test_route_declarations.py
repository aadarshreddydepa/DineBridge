from django.urls import get_resolver


def test_every_route_declares_how_it_is_protected():
    undeclared = [str(pattern.pattern) for pattern in get_resolver().url_patterns
                  if str(pattern.pattern).startswith(("api/", "q/", "healthz"))
                  and getattr(pattern.callback, "route_kind", None) not in {"staff", "guest", "public"}]
    assert undeclared == []
