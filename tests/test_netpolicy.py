from __future__ import annotations

from loadlab.netpolicy import (
    host_permitted,
    is_same_machine,
    parse_allow_entry,
    parse_http_url,
    path_permitted,
    probe_url,
)


def test_rejects_non_http_and_credentials():
    assert parse_http_url("javascript:alert(1)") is None
    assert parse_http_url("file:///c:/windows") is None
    assert parse_http_url("http://user:secret@example.com/") is None
    assert parse_http_url("http://169.254.169.254/latest") is None
    assert parse_http_url("http://127.0.0.1:8766/guide").host == "127.0.0.1"


def test_allowlist_is_host_and_port_specific():
    parsed = parse_http_url("http://127.0.0.1:8766/guide")
    entries = [parse_allow_entry("127.0.0.1")]
    assert host_permitted(parsed.url, entries, parsed.port)
    assert not host_permitted("http://example.com/guide", entries, parsed.port)
    assert not host_permitted("http://127.0.0.1:9/guide", [parse_allow_entry("127.0.0.1:8766")], 80)


def test_path_rules_reject_traversal_and_prefix_tricks():
    assert path_permitted("/guide", ["/"])
    assert path_permitted("/guide/page", ["/guide"])
    assert not path_permitted("/guidepost", ["/guide"])
    assert not path_permitted("/../secret", ["/"])


def test_loopback_is_the_same_machine():
    assert is_same_machine("127.0.0.1")
    assert is_same_machine("localhost")


def test_redirect_outside_allowlist_is_blocked(client):
    from tests.conftest import demo_url

    url = demo_url(client)
    result = probe_url(
        f"{url}/redirect-out",
        [parse_allow_entry("127.0.0.1")],
        ["/"],
        parse_http_url(url + "/").port,
    )
    assert not result.ok
    assert "allowlist" in result.message.lower() or "blocked" in result.message.lower()


def test_internal_redirect_is_allowed(client):
    from tests.conftest import demo_url

    url = demo_url(client)
    parsed = parse_http_url(url + "/redirect-in")
    result = probe_url(parsed.url, [parse_allow_entry("127.0.0.1")], ["/"], parsed.port)
    assert result.ok
    assert result.status == 200
