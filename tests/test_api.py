import time

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app, event_stream
from backend.state import State
from tests.test_state import message

TOKEN = "synthetic-test-token-0000000000000000"


@pytest.fixture
def client():
    return TestClient(create_app(TOKEN), base_url="http://127.0.0.1:8765",
                      client=("127.0.0.1", 40000))


def post(client, **changes):
    packet = message(session_started_at=time.time(), observed_at=time.time(), **changes)
    return client.post("/internal/telemetry", json=packet.model_dump(mode="json"),
                       headers={"Authorization": f"Bearer {TOKEN}"})


def test_authentication_required_and_body_not_echoed(client):
    response = client.post("/internal/telemetry", json={"secret": "do-not-echo"})
    assert response.status_code == 401
    assert "do-not-echo" not in response.text


def test_overview_receives_normalized_snapshot(client):
    assert post(client).status_code == 202
    view = client.get("/api/overview").json()
    assert view["sources"]["ami"]["status"] == "fresh"
    assert view["sources"]["os"]["status"] == "missing"


def test_unknown_fields_and_wrong_pbx_rejected_without_echo(client):
    packet = message().model_dump(mode="json")
    packet["secret"] = "do-not-echo"
    response = client.post("/internal/telemetry", json=packet,
                           headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 422
    assert "do-not-echo" not in response.text
    packet.pop("secret")
    packet["pbx_id"] = "different-pbx"
    assert client.post("/internal/telemetry", json=packet,
                       headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 422


def test_chunked_body_size_limit(client):
    response = client.post("/internal/telemetry", content=iter([b" " * 600000] * 2),
                           headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 413


def test_non_loopback_and_wrong_host_rejected():
    remote = TestClient(create_app(TOKEN), base_url="http://127.0.0.1",
                        client=("192.0.2.1", 50000))
    assert remote.get("/api/overview").status_code == 403
    local = TestClient(create_app(TOKEN), base_url="http://evil.example",
                       client=("127.0.0.1", 50000))
    assert local.get("/api/overview").status_code == 400


def test_security_headers_and_local_assets(client):
    for path in ["/", "/static/app.js", "/static/style.css", "/api/overview"]:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'self'" in response.headers["content-security-policy"]
    assert client.post("/api/originate").status_code == 404


def test_empty_token_fails_closed():
    with pytest.raises(ValueError):
        create_app("")


@pytest.mark.anyio
async def test_sse_emits_full_current_overview():
    state = State()
    state.apply(message(), now=1000, monotonic=0)
    stream = event_stream(state)
    event = await anext(stream)
    assert event.startswith("event: overview\ndata: ")
    assert '"demo": true' in event
    assert '"sequence": 1' in event
    await stream.aclose()


@pytest.fixture
def anyio_backend():
    return "asyncio"
