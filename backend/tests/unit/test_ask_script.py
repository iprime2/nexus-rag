"""``scripts/ask.py``: one question from the terminal, a structured answer."""

import ast
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from scripts import ask

KEY = "nxr_test-key"
ANSWERED: dict[str, Any] = {
    "answer": "Keep them for 24 months [S1][S2].",
    "insufficient_evidence": False,
    "citations": [
        {"source_id": "S1", "title": "AC_43-9D", "pages": [3, 4]},
        {"source_id": "S2", "title": None, "pages": [10, 10]},
    ],
    "uncited": False,
    "invalid_citations_removed": 0,
    "usage": {"provider": "gemini", "model": "flash", "input_tokens": 2856, "output_tokens": 67},
    "degraded": [],
    "timings_ms": {"total": 1624},
}
REFUSED: dict[str, Any] = ANSWERED | {
    "answer": "The available documents don't contain enough information to answer this question.",
    "insufficient_evidence": True,
    "citations": [],
    "usage": None,
}


class Api(HTTPServer):
    """A stand-in for NexusRAG that remembers the request."""

    status, reply = 200, ANSWERED
    seen: dict[str, Any]


class Handler(BaseHTTPRequestHandler):
    server: Api

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen = {
            "path": self.path,
            "key": self.headers["Authorization"],
            "body": json.loads(body),
        }
        self.send_response(self.server.status)
        self.end_headers()
        self.wfile.write(json.dumps(self.server.reply).encode())

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    server = Api(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NEXUS_API_KEY", KEY)
    monkeypatch.setenv("NEXUS_API_URL", f"http://127.0.0.1:{server.server_port}")
    yield server
    server.shutdown()
    server.server_close()


def test_the_question_and_the_key_reach_the_api(api: Api) -> None:
    assert ask.main(['How long is "24 months"?']) == 0
    assert api.seen == {
        "path": "/v1/query",
        "key": f"ApiKey {KEY}",
        "body": {"question": 'How long is "24 months"?'},  # quotes don't break it
    }


def test_the_answer_is_structured(api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    ask.main(["How long?"])
    assert capsys.readouterr().out == (
        "\nQUESTION\n  How long?\n"
        "\nANSWER\n  Keep them for 24 months [S1][S2].\n"
        "\nSOURCES\n  [S1] AC_43-9D, pages 3 to 4\n  [S2] (untitled), page 10\n"
        "\nDETAILS\n  Status: answered\n  Model:  gemini/flash\n  Tokens: 2856 in, 67 out\n"
        "  Time:   1.6 s\n"
    )


def test_a_refusal_is_a_result_not_a_failure(api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply = REFUSED
    assert ask.main(["Tire pressure?"]) == 0
    out = capsys.readouterr().out
    assert "Status: not enough information in the documents" in out
    assert "SOURCES\n  none\n" in out and "Model:  not asked" in out


def test_stand_ins_and_missing_sources_are_pointed_out(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply = ANSWERED | {"degraded": ["fake_llm"], "uncited": True}
    ask.main(["How long?"])
    out = capsys.readouterr().out
    assert "WARNINGS" in out and "fake_llm" in out and "names no source" in out


def test_json_is_the_unchanged_reply(api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    assert ask.main(["How long?", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == ANSWERED


@pytest.mark.parametrize(
    ("status", "reply", "told"),
    [
        (401, {"detail": "Missing or invalid API key"}, "NEXUS_API_KEY"),
        (503, {"code": "LLM_UNAVAILABLE", "detail": "The answer model failed."}, "LLM_UNAVAILABLE"),
        (500, ["not a problem object"], "HTTP 500"),
    ],
)
def test_an_error_of_the_api_is_explained(
    api: Api, capsys: pytest.CaptureFixture[str], status: int, reply: Any, told: str
) -> None:
    api.status, api.reply = status, reply
    assert ask.main(["How long?"]) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and told in printed.err and KEY not in printed.err


def test_without_a_key_nothing_is_sent(
    api: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NEXUS_API_KEY", " ")
    assert ask.main(["How long?"]) == 1
    assert "NEXUS_API_KEY" in capsys.readouterr().err and not hasattr(api, "seen")


def test_a_stopped_program_is_explained(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NEXUS_API_KEY", KEY)
    monkeypatch.setenv("NEXUS_API_URL", "http://127.0.0.1:9")
    assert ask.main(["How long?"]) == 1
    assert "docker compose up -d --wait" in capsys.readouterr().err


def test_a_broken_key_is_explained_without_showing_it(
    api: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NEXUS_API_KEY", f"{KEY}\n{KEY}")
    assert ask.main(["How long?"]) == 1
    err = capsys.readouterr().err
    assert "NEXUS_API_KEY" in err and KEY not in err


def test_it_runs_with_the_python_of_a_mac() -> None:
    source = Path(ask.__file__).read_text()
    tree = ast.parse(source, feature_version=(3, 9))  # macOS ships 3.9
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    standard = {"__future__", "argparse", "json", "os", "sys", "textwrap", "typing"}
    assert imported <= standard | {"urllib.error", "urllib.request"}  # nothing to install
