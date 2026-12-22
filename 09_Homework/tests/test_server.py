"""The web server: the page, the list of agents, and the stream of events for a button."""

import json

from starlette.testclient import TestClient

from app.server import create_app


def fake_runner(log):
    async def run(button, prompt, session_id=None):
        log.append((button, prompt, session_id))
        yield {"type": "start", "agent": "x", "label": "X"}
        yield {"type": "text", "text": "Ahoj"}
        yield {"type": "done", "turns": 1, "cost_usd": 0.001, "seconds": 0.5, "session_id": "abc"}
    return run


def lines(response):
    return [json.loads(l) for l in response.text.splitlines() if l]


def test_the_page_has_one_field_and_the_buttons_come_from_the_server():
    client = TestClient(create_app())
    page = client.get("/")
    assert page.status_code == 200 and "<textarea" in page.text and "/api/run" in page.text and "ANTHROPIC" not in page.text
    assert [a["agent"] for a in client.get("/api/agents").json()] == ["recipe-expert", "order-agent", "recipe-writer"]


def test_the_button_and_the_question_reach_the_runner_and_the_events_stream_back():
    log = []
    response = TestClient(create_app(fake_runner(log))).post("/api/run", json={"button": "2", "prompt": "Kolik máme vajec?"})
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert log == [("2", "Kolik máme vajec?", None)]
    assert [e["type"] for e in lines(response)] == ["start", "text", "done"]


def test_a_broken_request_is_refused_without_calling_an_agent():
    log = []
    client = TestClient(create_app(fake_runner(log)))
    assert client.post("/api/run", content="not json", headers={"Content-Type": "application/json"}).status_code == 400
    assert log == []


def test_a_runner_that_fails_does_not_take_the_server_down():
    async def broken(button, prompt):
        yield {"type": "start", "agent": "x", "label": "X"}
        raise RuntimeError("boom")
    client = TestClient(create_app(broken), raise_server_exceptions=False)
    try:
        client.post("/api/run", json={"button": "1", "prompt": "x"})
    except Exception:
        pass
    assert client.get("/healthz").text == "ok"


def test_the_session_id_from_the_page_reaches_the_runner():
    log = []
    sid = "123e4567-e89b-12d3-a456-426614174000"
    TestClient(create_app(fake_runner(log))).post("/api/run", json={"button": "3", "prompt": "dál", "session_id": sid})
    assert log == [("3", "dál", sid)]
