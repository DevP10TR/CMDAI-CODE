"""Steps of the agent share one connection, and a closed one does not stop them."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from cmdai.core import providers


@pytest.fixture
def server(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            state.ports.append(self.client_address[1])
            state.cookies.append(self.headers.get("Cookie"))
            self.send_response(200)
            self.send_header("Set-Cookie", "a=b")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for line in ('data: ' + json.dumps({"choices": [{"delta": {"content": "hi"}}]}), "data: [DONE]"):
                data = (line + "\n\n").encode()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.flush()
            time.sleep(state.tail)
            self.wfile.write(b"0\r\n\r\n")
            self.close_connection = state.close

        def log_message(self, *args):
            pass

    state = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.ports, state.cookies, state.close, state.tail = [], [], False, 0
    state.daemon_threads = True
    threading.Thread(target=state.serve_forever, daemon=True).start()
    monkeypatch.setitem(providers.PROVIDERS_CATALOG, "own", providers.ProviderInfo(
        id="own", name="own", base_url=f"http://127.0.0.1:{state.server_port}/v1", key_url="", provider_type="openai", default_models=[]))
    monkeypatch.setitem(providers._HTTP, "session", None)
    yield state
    state.shutdown()


def ask():
    return providers.stream_chat_completion(
        provider_id="own", model_id="m", messages=[{"role": "user", "content": "x"}])[0]


def wait_for_drain():
    for _ in range(100):
        if not any(t.name == "cmdai-stream-drain" for t in threading.enumerate()):
            return
        time.sleep(0.02)


def test_requests_share_one_connection_and_no_cookies(server):
    for _ in range(3):
        assert ask() == "hi"
        wait_for_drain()
    assert len(set(server.ports)) == 1
    assert server.cookies == [None] * 3


def test_a_closed_connection_is_replaced_at_once(server):
    server.close = True
    started = time.monotonic()
    for _ in range(3):
        assert ask() == "hi"
        wait_for_drain()
    assert len(set(server.ports)) == 3 and time.monotonic() - started < 2


def test_a_failure_on_a_kept_connection_reconnects_without_waiting(server, monkeypatch):
    assert ask() == "hi"
    wait_for_drain()
    real, calls = providers.requests.Session.post, []

    def post(self, *args, **kwargs):
        calls.append(self)
        if len(calls) == 1:
            raise providers.requests.exceptions.ConnectionError("Connection aborted")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(providers.requests.Session, "post", post)
    started = time.monotonic()
    assert ask() == "hi"
    assert len(calls) == 2 and calls[0] is not calls[1] and time.monotonic() - started < 0.9


def test_a_server_that_keeps_the_stream_open_does_not_delay_the_answer(server):
    server.tail = 1.0
    started = time.monotonic()
    assert ask() == "hi"
    assert time.monotonic() - started < 0.8
