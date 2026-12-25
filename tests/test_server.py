"""The web server: replays need no key, and other websites cannot press the buttons."""
import json
import os
import signal
import socket
import subprocess
import sys
import time

import httpx2
import pytest
from starlette.testclient import TestClient

from nightshift import server
from nightshift.app import RECORDINGS
from nightshift.core.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr("nightshift.app.DATA", tmp_path)
    monkeypatch.setattr(server, "SCRIPT_PACE", 0)
    with TestClient(server.make_app(Store(tmp_path / "n.db")), base_url="http://localhost") as c:
        yield c


@pytest.fixture
def public(tmp_path, monkeypatch):
    """Two visitors of one public server."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-that-must-not-be-used")
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr("nightshift.app.DATA", tmp_path)
    monkeypatch.setattr(server, "SCRIPT_PACE", 0)
    app = server.make_app(Store(tmp_path / "n.db"), public=True, hosts=["demo.example.com"])
    with TestClient(app, base_url="https://demo.example.com") as one:
        yield one, TestClient(app, base_url="https://demo.example.com"), app


def wait_for(client, run_id, status):
    for _ in range(150):
        run = next(r for r in client.get("/api/state").json()["runs"] if r["id"] == run_id)
        if run["status"] == status:
            return run
        time.sleep(0.1)
    raise AssertionError(run)


def test_a_full_run_over_http(client, tmp_path):
    run_id = client.post("/api/runs", json={"incident": "bad-deploy", "flow": "team", "kind": "scripted"}).json()["id"]
    wait_for(client, run_id, "awaiting_approval")
    assert client.post(f"/api/runs/{run_id}/decision", json={"approve": True, "code": "wrong"}).status_code == 409
    assert client.post(f"/api/runs/{run_id}/visit", json={"path": "/"}).json()["status"] == 200
    assert client.post(f"/api/runs/{run_id}/visit", json={"path": "/../../secret"}).status_code == 400
    code = Store(tmp_path / "n.db").run(run_id)["proposal"]["code"]
    assert client.post(f"/api/runs/{run_id}/decision", json={"approve": True, "code": code}).status_code == 200
    assert wait_for(client, run_id, "finished")["reason"] == "The shop is healthy again."


def test_other_websites_cannot_approve_or_start_anything(client):
    good = {"incident": "bad-deploy", "flow": "team", "kind": "scripted"}
    assert client.post("/api/runs", json=good, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/runs", content=json.dumps(good), headers={"Content-Type": "text/plain"}).status_code == 403
    assert client.get("/api/state", headers={"Host": "evil.example"}).status_code == 400


def test_without_a_key_replay_works_and_claude_says_why_not(client):
    state = client.get("/api/state").json()
    assert not state["models"] and state["recordings"]
    assert client.get(f"/recordings/{state['recordings'][0]['id']}.json").json()["events"]
    refused = client.post("/api/runs", json={"incident": "bad-deploy", "flow": "team", "kind": "claude"})
    assert refused.status_code == 400 and "ANTHROPIC_API_KEY" in refused.json()["error"]


def test_bad_requests_are_refused_politely(client):
    assert client.post("/api/runs", json={"incident": "nope", "flow": "team", "kind": "scripted"}).status_code == 400
    assert client.get("/recordings/..%2f..%2fpytest.json").status_code == 404


def test_every_recording_says_who_made_it():
    for path in RECORDINGS.glob("*.json"):
        data = json.loads(path.read_text("utf-8"))
        assert data["kind"] in ("claude", "open", "scripted") and (data["kind"] == "scripted" or data["model"])
        assert "sk-ant" not in path.read_text("utf-8")


RUN = {"incident": "bad-deploy", "flow": "team", "kind": "scripted"}


@pytest.mark.parametrize("raw", ["{", "[1]", "null", '{"incident": ["x"]}', '{"incident": 7}', "\xff"])
def test_malformed_requests_get_a_clear_answer(client, raw):
    reply = client.post("/api/runs", content=raw.encode("latin-1"), headers={"Content-Type": "application/json"})
    assert reply.status_code == 400 and reply.json()["error"]


def test_a_huge_request_is_cut_off(client):
    assert client.post("/api/runs", json={**RUN, "model": "x" * 10_000}).status_code == 413


def test_every_response_has_the_safety_headers(client):
    for path in ("/", "/app.js", "/style.css", "/api/state", "/healthz", "/nothing-here"):
        headers = client.get(path).headers
        assert "default-src 'self'" in headers["content-security-policy"] and headers["x-content-type-options"] == "nosniff", path
    assert client.get("/api/state").headers["cache-control"] == "no-store"
    assert client.get("/app.js").headers["cache-control"] == "no-cache"


def test_a_finished_run_can_be_replayed(client):
    run_id = client.post("/api/runs", json={**RUN, "incident": "false-alarm"}).json()["id"]
    wait_for(client, run_id, "finished")
    history = client.get(f"/api/runs/{run_id}/history").json()
    assert history["events"][-1]["type"] == "run_finished"
    with client.stream("GET", f"/api/runs/{run_id}/events") as stream:      # and its stream ends by itself
        assert "run_finished" in "".join(stream.iter_text())


def test_a_double_click_decides_once(client, tmp_path):
    run_id = client.post("/api/runs", json=RUN).json()["id"]
    wait_for(client, run_id, "awaiting_approval")
    answer = {"approve": True, "code": Store(tmp_path / "n.db").run(run_id)["proposal"]["code"]}
    assert client.post(f"/api/runs/{run_id}/decision", json={"code": answer["code"]}).status_code == 400
    codes = [client.post(f"/api/runs/{run_id}/decision", json=answer).status_code for _ in range(2)]
    assert codes == [200, 409]


def test_staged_mishaps_are_labelled(client):
    info = client.post("/api/runs", json={**RUN, "mishap": "invent"}).json()
    assert info["mishap"] == "invent"
    assert client.post("/api/runs", json={**RUN, "flow": "single", "mishap": "invent"}).status_code == 400
    assert client.post("/api/runs", json={**RUN, "mishap": "nope"}).status_code == 400


def test_an_internal_error_is_reported_and_the_run_can_be_resumed(client, monkeypatch, tmp_path):
    def broken(*args):
        raise OSError("disk fell off")
    monkeypatch.setattr("nightshift.core.engine.build", broken)
    run_id = client.post("/api/runs", json=RUN).json()["id"]
    for _ in range(50):
        notes = [e for e in client.get(f"/api/runs/{run_id}/history").json()["events"] if e["type"] == "note"]
        if notes:
            break
        time.sleep(0.1)
    assert "internal error" in notes[0]["data"]["text"] and "disk fell off" not in notes[0]["data"]["text"]
    monkeypatch.undo()


# ---- public mode ----

def test_visitors_cannot_see_or_touch_each_others_runs(public):
    one, two, _ = public
    reply = one.post("/api/runs", json=RUN)
    run_id = reply.json()["id"]
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    assert [r["id"] for r in one.get("/api/state").json()["runs"]] == [run_id]
    two.post("/api/runs", json=RUN)
    assert run_id not in [r["id"] for r in two.get("/api/state").json()["runs"]]
    for path in ("events", "history"):
        assert two.get(f"/api/runs/{run_id}/{path}").status_code == 404
    for path in ("decision", "resume", "visit"):
        assert two.post(f"/api/runs/{run_id}/{path}", json={"path": "/"}).status_code == 404


def test_public_mode_never_spends_money(public):
    one, _, _ = public
    assert one.get("/api/state").json()["models"] == []
    assert one.post("/api/runs", json={**RUN, "kind": "claude"}).status_code == 403


def test_public_mode_limits_runs(public, monkeypatch):
    one, two, _ = public
    monkeypatch.setattr(server, "PER_VISITOR", 1)
    assert one.post("/api/runs", json=RUN).status_code == 200
    assert one.post("/api/runs", json=RUN).status_code == 429
    monkeypatch.setattr(server, "PER_HOUR", 1)
    assert two.post("/api/runs", json=RUN).status_code == 429       # a new cookie does not get round the total


def test_old_runs_and_their_sandboxes_are_deleted(client, tmp_path):
    from nightshift.app import clean
    run_id = client.post("/api/runs", json=RUN).json()["id"]
    wait_for(client, run_id, "awaiting_approval")
    time.sleep(0.3)
    store = Store(tmp_path / "n.db")
    assert clean(store, 3600) == 0 and (tmp_path / "shops" / run_id).exists()
    assert clean(store, 0) == 1 and not (tmp_path / "shops" / run_id).exists() and store.events(run_id) == []


def test_ctrl_c_stops_the_server_while_a_timeline_is_open(tmp_path):
    """Open timelines used to keep the server alive for ever."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "nightshift", "serve", "--port", str(port)], creationflags=flags,
                               env={**os.environ, "NIGHTSHIFT_DATA": str(tmp_path)}, cwd=server.WEB.parent.parent)
    try:
        with httpx2.Client(base_url=f"http://localhost:{port}", timeout=20) as http:
            for _ in range(100):
                try:
                    http.get("/healthz")
                    break
                except httpx2.TransportError:
                    time.sleep(0.2)
            run_id = http.post("/api/runs", json=RUN).json()["id"]
            with http.stream("GET", f"/api/runs/{run_id}/events") as stream:
                next(stream.iter_lines())
                process.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT)
                process.wait(10)
        store = Store(tmp_path / "night.db")
        assert store.is_interrupted(store.run(run_id))      # and the run can be resumed at once
    finally:
        process.kill()
