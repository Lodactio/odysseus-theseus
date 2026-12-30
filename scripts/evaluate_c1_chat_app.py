#!/usr/bin/env python3
"""Exercise a synthetic two-turn chat through an isolated app and local model.

This is a keyword observation, not an assessment of answer quality or tools.
The endpoint must be a local OpenAI-compatible server. No private history is used.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.helpers.live_app import LiveApp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5001")
    parser.add_argument("--model", default="koboldcpp/gemma-4-26B-A4B-APEX-I-Compact")
    args = parser.parse_args()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip())
    print(json.dumps({"revision": revision, "worktree_dirty": dirty, "model": args.model}), flush=True)
    app = LiveApp(SimpleNamespace(url=args.url))
    try:
        with app.client(timeout=120) as client:
            created = client.post("/api/session", data={
                "name": "Synthetic test", "endpoint_id": "fake", "model": args.model,
                "skip_validation": "true",
            })
            created.raise_for_status()
            session = created.json()["id"]
            for text in ("For this test, the amber classifier was broken and the blue classifier worked.",
                         "Which classifier was broken?"):
                response = client.post("/api/chat_stream", data={
                    "message": text, "session": session, "mode": "chat", "selected_model": args.model,
                })
                response.raise_for_status()
                events = []
                for line in response.text.splitlines():
                    if line.startswith("data: "):
                        try:
                            events.append(json.loads(line[6:]))
                        except ValueError:
                            pass
                print(json.dumps({
                    "http_status": response.status_code, "events": len(events),
                    "amber_in_stream": "amber" in response.text.lower(),
                }), flush=True)
    finally:
        app.close()


if __name__ == "__main__":
    main()
