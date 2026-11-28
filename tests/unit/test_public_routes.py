import importlib

import pytest
from fastapi.testclient import TestClient

from core.permissions import SELF_ROUTES, path_pattern, self_route_table
from core.settings import get_settings


def build_app(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    import services.api.main as api_main

    return importlib.reload(api_main).app


@pytest.fixture(autouse=True)
def clear_settings_cache():
    yield
    get_settings.cache_clear()


@pytest.fixture
def client(monkeypatch):
    return TestClient(build_app(monkeypatch, INTERNAL_API_TOKEN="tok", INVITE_SIGNING_KEY="k" * 32))


def test_join_page_is_served_without_auth(client):
    response = client.get("/join/anything")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "livekit-client" in response.text
    assert response.headers["cache-control"] == "no-store"


def test_join_page_is_locked_down(client):
    response = client.get("/join/anything")
    csp = response.headers["content-security-policy"]

    assert "default-src 'none'" in csp
    assert "script-src 'self' https://cdn.jsdelivr.net" in csp
    assert "'unsafe-inline'" not in csp
    assert "frame-ancestors 'none'" in csp
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "microphone=(self)" in response.headers["permissions-policy"]


def test_join_page_has_no_inline_code_and_pins_livekit(client):
    html = client.get("/join/anything").text

    assert "<style" not in html
    assert "<script>" not in html
    assert " on" not in html.replace(" only", "")  # no inline event handlers
    assert 'integrity="sha384-' in html
    assert 'src="/join/assets/join.js"' in html


def test_join_assets_are_served_with_the_same_policy(client):
    js = client.get("/join/assets/join.js")
    css = client.get("/join/assets/join.css")

    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert "default-src 'none'" in js.headers["content-security-policy"]


def test_only_known_join_assets_are_served(client):
    assert client.get("/join/assets/join.html").status_code == 404
    assert client.get("/join/assets/..%2F..%2Fmain.py").status_code == 404


def test_connect_src_follows_the_livekit_server(monkeypatch):
    from services.api.routes.public_invites import join_page_headers

    monkeypatch.setenv("LIVEKIT_URL", "wss://demo-abc.livekit.cloud")
    get_settings.cache_clear()
    assert "wss://*.livekit.cloud https://*.livekit.cloud" in join_page_headers()["Content-Security-Policy"]

    monkeypatch.setenv("LIVEKIT_URL", "wss://rtc.example.com:7880")
    get_settings.cache_clear()
    policy = join_page_headers()["Content-Security-Policy"]
    assert "wss://rtc.example.com:7880 https://rtc.example.com:7880" in policy
    assert "livekit.cloud" not in policy


def test_an_invalid_invite_token_is_not_found(client):
    assert client.get("/public/invites/not-a-token").status_code == 404
    assert client.post("/public/invites/not-a-token/join").status_code == 404


def test_invite_links_without_a_signing_key_are_unavailable_not_a_crash(monkeypatch):
    client = TestClient(build_app(monkeypatch, INTERNAL_API_TOKEN="tok", INVITE_SIGNING_KEY=""))

    assert client.get("/public/invites/anything").status_code == 503
    assert client.post("/public/invites/anything/join").status_code == 503


def test_starting_a_screening_requires_a_bearer_token(client):
    org = "00000000-0000-0000-0000-0000000000aa"
    app_id = "00000000-0000-0000-0000-0000000000bb"

    response = client.post(f"/tenants/{org}/applications/{app_id}/screenings", json={"channel": "email"})

    assert response.status_code == 401


def test_me_requires_a_bearer_token(client):
    assert client.get("/me").status_code == 401


def test_every_self_route_is_served(client):
    paths = client.get("/openapi.json").json()["paths"]

    for method, template in SELF_ROUTES:
        assert template in paths
        assert method.lower() in paths[template]


def test_self_route_table_is_anchored():
    assert self_route_table() == [
        {"method": "GET", "pattern": path_pattern("/me")},
        {"method": "POST", "pattern": path_pattern("/organizations")},
        {"method": "GET", "pattern": path_pattern("/provider-catalogue")},
    ]
    assert path_pattern("/me") == "^/me$"
    assert path_pattern("/organizations") == "^/organizations$"
