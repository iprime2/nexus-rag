#!/usr/bin/env python3
"""Ask NexusRAG one question and print a structured answer.

    export NEXUS_API_KEY=nxr_...
    python3 backend/scripts/ask.py "How long do I keep the records of a transponder test?"
    python3 backend/scripts/ask.py "..." --json

The key comes only from the environment: as an argument it would end up in the shell's
history. It doesn't belong in ``.env``: that file is for the program's own settings.
``NEXUS_API_URL`` changes the address (default http://localhost:8000).

Only the standard library, and Python 3.9 is enough, so it runs without installing anything.
Exit code: 0 for a result (also "not enough information"), 1 for a failure.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = "http://localhost:8000"
TIMEOUT_SECONDS = 130  # a little more than the 120 s that the API gives an answer


class AskError(Exception):
    """A failure, explained for the person at the terminal."""


def ask(question: str, key: str, url: str) -> dict[str, Any]:
    request = urllib.request.Request(  # noqa: S310 - the address is the user's own setting
        f"{url.rstrip('/')}/v1/query",
        data=json.dumps({"question": question}).encode(),
        headers={"Authorization": f"ApiKey {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            reply: dict[str, Any] = json.load(response)
            return reply
    except urllib.error.HTTPError as error:
        raise AskError(explain(error.code, error.read())) from error
    except OSError as error:  # refused, lost, or timed out (3.9 has its own timeout class)
        raise AskError(
            f"No answer from {url}. Is NexusRAG running? docker compose up -d --wait"
        ) from error
    except ValueError as error:  # never quoted: the text can hold the key
        raise AskError(
            f"No usable reply from {url}. Is it NexusRAG, and is NEXUS_API_KEY one line?"
        ) from error


def explain(status: int, body: bytes) -> str:
    try:
        problem = json.loads(body)
    except ValueError:
        problem = None
    if not isinstance(problem, dict):
        return f"NexusRAG answered HTTP {status}."
    if status == 401:
        return f"{problem.get('detail')}. Check NEXUS_API_KEY, or create a new key."
    return f"{problem.get('code', f'HTTP {status}')}: {problem.get('detail')}"


def render(question: str, reply: dict[str, Any]) -> str:
    sources = []
    for citation in reply["citations"]:
        first, last = citation["pages"]
        pages = f"page {first}" if first == last else f"pages {first} to {last}"
        sources.append(f"[{citation['source_id']}] {citation['title'] or '(untitled)'}, {pages}")

    refused = reply["insufficient_evidence"]
    details = [f"Status: {'not enough information in the documents' if refused else 'answered'}"]
    if usage := reply["usage"]:
        details.append(f"Model:  {usage['provider']}/{usage['model']}")
        details.append(f"Tokens: {usage['input_tokens']} in, {usage['output_tokens']} out")
    else:
        details.append("Model:  not asked, nothing similar enough was found")
    details.append(f"Time:   {reply['timings_ms'].get('total', 0) / 1000:.1f} s")

    warnings = []
    if reply["degraded"]:
        warnings.append(f"Not a normal answer: {', '.join(reply['degraded'])}")
    if reply["uncited"]:
        warnings.append("The answer names no source: don't rely on it")

    sections = {
        "QUESTION": wrap(question),
        "ANSWER": wrap(reply["answer"]),
        "SOURCES": sources or ["none"],
        "DETAILS": details,
        "WARNINGS": warnings,
    }
    return "".join(
        f"\n{title}\n" + "".join(f"  {line}\n" for line in lines)
        for title, lines in sections.items()
        if lines
    )


def wrap(text: str) -> list[str]:
    return [part for line in text.splitlines() for part in textwrap.wrap(line, 90) or [""]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ask NexusRAG one question.")
    parser.add_argument("question", help="the question, in quotes")
    parser.add_argument("--json", action="store_true", help="print the unchanged reply as JSON")
    args = parser.parse_args(argv)

    key = os.environ.get("NEXUS_API_KEY", "").strip()
    try:
        if not key:
            raise AskError("NEXUS_API_KEY is empty. Set it first: export NEXUS_API_KEY=...")
        reply = ask(args.question, key, os.environ.get("NEXUS_API_URL") or DEFAULT_URL)
    except AskError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(reply, indent=2, ensure_ascii=False))
    else:
        print(render(args.question, reply), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
