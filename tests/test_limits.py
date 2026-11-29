from unittest.mock import patch

import pytest
from django.test import RequestFactory, override_settings

from api.errors import DomainError
from api.security.limits import Limit, client_ip


def test_allows_up_to_limit_then_rejects(frozen_limit_clock):
    limit = Limit("t_basic", 3, 60)
    for _ in range(3):
        limit.hit("someone")
    with pytest.raises(DomainError) as caught:
        limit.hit("someone")
    assert caught.value.status == 429 and caught.value.code == "RATE_LIMITED"
    assert 1 <= caught.value.details["retry_after"] <= 60


def test_identities_are_independent():
    limit = Limit("t_ident", 1, 60)
    limit.hit("a")
    limit.hit("b")


def test_cache_failure_fails_open_or_closed():
    with patch("api.security.limits.cache.add", side_effect=ConnectionError("redis down")):
        Limit("t_open", 1, 60).hit("x")
        with pytest.raises(DomainError) as caught:
            Limit("t_closed", 1, 60, fail_closed=True).hit("x")
    assert caught.value.status == 503


def test_client_ip_uses_trusted_proxy_count():
    request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="203.0.113.9, 10.0.0.1", REMOTE_ADDR="10.0.0.2")
    with override_settings(TRUSTED_PROXY_COUNT=0):
        assert client_ip(request) == "10.0.0.2"
    with override_settings(TRUSTED_PROXY_COUNT=1):
        assert client_ip(request) == "10.0.0.1"
    with override_settings(TRUSTED_PROXY_COUNT=2):
        assert client_ip(request) == "203.0.113.9"


def _ip(address):
    with override_settings(TRUSTED_PROXY_COUNT=0):
        return client_ip(RequestFactory().get("/", REMOTE_ADDR=address))


def test_client_ip_groups_ipv6_addresses_by_their_64():
    """One IPv6 customer controls a whole /64, so per-address buckets would be unlimited."""
    assert _ip("2001:db8:1:2::1") == _ip("2001:db8:1:2:ffff:ffff:ffff:ffff") == "2001:db8:1:2::"
    assert _ip("2001:db8:1:3::1") != _ip("2001:db8:1:2::1")
    assert _ip("203.0.113.9") == "203.0.113.9"
    assert _ip("::ffff:203.0.113.9") == "203.0.113.9"
    assert _ip("not-an-address") == "not-an-address"
    assert _ip("") == ""


def test_client_ip_normalises_the_forwarded_address_too():
    request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="2001:db8:aa:bb:1:2:3:4", REMOTE_ADDR="10.0.0.2")
    with override_settings(TRUSTED_PROXY_COUNT=1):
        assert client_ip(request) == "2001:db8:aa:bb::"
