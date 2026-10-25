"""Replay the interrupted Analyst in a copied OpenCode DB and artifact workspace.

Default mode captures the native request using a deterministic local provider.
--real forwards a bounded number of Analyst requests to the configured DeepSeek
endpoint. Tools run only in the copied workspace; hardware tools remain denied.
"""

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK = "task-aba9ba933b93821b"
CONVERSATION = "task-cb5afa2f3fd11b1b"
SESSION = "ses_e8e57f8e8ffe3gfOCnc1hm3FYe"
ROOT_SESSION = "ses_e8e5ff3b4ffeM7nRFn6OGm766w"
CUTOFF = 1792908357502  # Before the first finish=length assistant message.


def fingerprints():
    directory = ROOT / ".cache/gnu-radio-agent/runs" / TASK
    return {
        str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in directory.rglob("*")
        if p.is_file()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--original-budget", action="store_true")
    parser.add_argument(
        "--output-budget",
        type=int,
        help="Set a budget only in the isolated Analyst copy",
    )
    parser.add_argument("--real", action="store_true")
    parser.add_argument(
        "--resume-from",
        type=Path,
        help="Continue an earlier isolated replay, retaining its tool feedback",
    )
    parser.add_argument("--max-provider-requests", type=int, default=1)
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=3600,
        help="Bound the whole native replay; allow a full-capacity response to finish",
    )
    parser.add_argument(
        "--test-handoff",
        action="store_true",
        help="Inject one synthetic length stop through the real parent/child host hooks",
    )
    args = parser.parse_args()
    if args.real and args.test_handoff:
        parser.error("--real and --test-handoff are separate experiments")
    if args.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")
    if args.max_provider_requests < 1 or args.max_provider_requests > 5:
        parser.error("--max-provider-requests must be between 1 and 5")
    if args.output_budget is not None and (
        args.output_budget < 1 or args.original_budget
    ):
        parser.error(
            "--output-budget must be positive and cannot be combined with --original-budget"
        )
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    host = output / "host"
    host.mkdir()
    snapshot = (args.resume_from.resolve() / "host") if args.resume_from else ROOT
    if args.resume_from and (
        not snapshot.is_relative_to(ROOT / ".cache")
        or not (snapshot / "data/opencode/opencode.db").is_file()
    ):
        parser.error(
            "--resume-from must be an existing replay beneath the project cache"
        )
    before = fingerprints()
    (output / "source-fingerprints.json").write_text(json.dumps(before, indent=2))
    cfg = json.loads((ROOT / "opencode.json").read_text())
    provider, model = cfg["model"].split("/", 1)
    model_config = cfg["provider"][provider]["models"][model]
    endpoint = cfg["provider"][provider]["options"]["baseURL"].rstrip("/")
    if endpoint != "https://api.deepseek.com":
        raise RuntimeError(
            "This replay requires the already-authorized official DeepSeek endpoint"
        )
    key = None
    if args.real:
        auth = json.loads(
            (ROOT / ".cache/opencode-data/opencode/auth.json").read_text()
        )
        key = (
            cfg["provider"][provider]["options"].get("apiKey") or auth[provider]["key"]
        )

    shutil.copytree(
        ROOT / ".opencode",
        host / ".opencode",
        ignore=shutil.ignore_patterns("node_modules"),
    )
    (host / ".opencode/node_modules").symlink_to(
        ROOT / ".opencode/node_modules", target_is_directory=True
    )
    if args.original_budget:
        agent = host / ".opencode/agents/simulation-analyst.md"
        agent.write_text(agent.read_text().replace("outputTokenBudget: 65536\n", ""))
    if args.output_budget is not None:
        agent = host / ".opencode/agents/simulation-analyst.md"
        text = agent.read_text()
        agent.write_text(
            text.replace(
                "mode: subagent\n",
                f"mode: subagent\noutputTokenBudget: {args.output_budget}\n",
                1,
            )
        )
    for name in ["src", ".venv"]:
        (host / name).symlink_to(ROOT / name, target_is_directory=True)
    for name in ["gnu-radio-blocks", "gnu-radio-environment"]:
        shutil.copytree(snapshot / ".cache" / name, host / ".cache" / name)
    for task in [TASK, CONVERSATION]:
        shutil.copytree(
            snapshot / ".cache/gnu-radio-agent/runs" / task,
            host / ".cache/gnu-radio-agent/runs" / task,
        )
    subprocess.run(["git", "init", "-q", str(host)], check=True)
    (host / ".gitignore").write_text("*\n")
    database = host / "data/opencode/opencode.db"
    database.parent.mkdir(parents=True)
    with (
        sqlite3.connect(
            f"file:{snapshot / ('data/opencode/opencode.db' if args.resume_from else '.cache/opencode-data/opencode/opencode.db')}?mode=ro",
            uri=True,
        ) as source,
        sqlite3.connect(database) as copied,
    ):
        source.backup(copied)
        if not args.resume_from:
            copied.execute(
                "DELETE FROM part WHERE message_id IN (SELECT id FROM message WHERE session_id=? AND time_created>=?)",
                (SESSION, CUTOFF),
            )
            copied.execute(
                "DELETE FROM message WHERE session_id=? AND time_created>=?",
                (SESSION, CUTOFF),
            )
        copied.execute(
            "UPDATE session SET directory=? WHERE directory=?",
            (str(host), str(snapshot)),
        )
        copied.execute(
            "UPDATE project SET worktree=? WHERE worktree=?", (str(host), str(snapshot))
        )

    requests = []
    forwarded = 0
    delegated = False

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            nonlocal forwarded, delegated
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            names = [t.get("function", {}).get("name") for t in body.get("tools", [])]
            analyst = "gnu-radio-dsp-experiment_submit" in names and "task" not in names
            requests.append(
                {
                    "analyst": analyst,
                    "max_tokens": body.get("max_tokens"),
                    "reasoning_effort": body.get("reasoning_effort"),
                    "tools": names,
                }
            )
            if analyst:
                (output / f"request-{len(requests)}.json").write_text(
                    json.dumps(body, ensure_ascii=False)
                )
            submitted = (
                host / ".cache/gnu-radio-agent/runs" / TASK / "dsp-experiment.json"
            ).exists()
            if (
                args.real
                and analyst
                and forwarded < args.max_provider_requests
                and not submitted
            ):
                forwarded += 1
                request = urllib.request.Request(
                    endpoint + "/chat/completions",
                    data=json.dumps(body).encode(),
                    headers={
                        "Authorization": "Bearer " + key,
                        "Content-Type": "application/json",
                    },
                )
                try:
                    with urllib.request.urlopen(request, timeout=120) as response:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        response_file = (
                            "response.sse"
                            if forwarded == 1
                            else f"response-{forwarded}.sse"
                        )
                        with (output / response_file).open("wb") as wire:
                            while chunk := response.read1(16384):
                                wire.write(chunk)
                                wire.flush()
                                self.wfile.write(chunk)
                                self.wfile.flush()
                    return
                except Exception as error:
                    (output / "provider-error.txt").write_text(type(error).__name__)
                    raise
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            finish = "stop"
            delta = {
                "role": "assistant",
                "content": "Replay capture complete. No further provider requests authorized.",
            }
            if args.test_handoff and "task" in names and not delegated:
                delegated = True
                delta = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "replay_delegate",
                            "type": "function",
                            "function": {
                                "name": "task",
                                "arguments": json.dumps(
                                    {
                                        "description": "Resume offline experiment design",
                                        "subagent_type": "simulation-analyst",
                                        "task_id": SESSION,
                                        "prompt": json.dumps(
                                            {
                                                "stage": "experiment_design",
                                                "goal": "Persist one complete offline experiment for the approved design.",
                                            }
                                        ),
                                    }
                                ),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            elif args.test_handoff and analyst:
                delta = {
                    "role": "assistant",
                    "reasoning_content": "Synthetic output-budget exhaustion fixture.",
                }
                finish = "length"
            for part, reason in [(delta, None), ({}, finish)]:
                chunk = {
                    "id": "replay-stop",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": model,
                    "choices": [{"index": 0, "delta": part, "finish_reason": reason}],
                }
                if reason == "length":
                    chunk["usage"] = {
                        "prompt_tokens": 100,
                        "completion_tokens": body["max_tokens"],
                        "completion_tokens_details": {
                            "reasoning_tokens": body["max_tokens"]
                        },
                    }
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # No real credential enters the copied config, DB or model request log.
    cfg["provider"] = {
        provider: {
            "npm": "@ai-sdk/openai-compatible",
            "name": "Replay",
            "options": {
                "baseURL": f"http://127.0.0.1:{server.server_port}",
                "apiKey": "local-replay",
            },
            "models": {model: model_config},
        }
    }
    cfg["enabled_providers"] = [provider]
    cfg["small_model"] = cfg["model"]
    (host / "opencode.json").write_text(json.dumps(cfg))
    env = {
        **os.environ,
        "PWD": str(host),
        "GRA_ROOT": str(host),
        "XDG_DATA_HOME": str(host / "data"),
        "XDG_STATE_HOME": str(host / "state"),
        "XDG_CACHE_HOME": str(host / "cache"),
        "OPENCODE_CONFIG_CONTENT": json.dumps(cfg),
    }
    env.pop("OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX", None)
    if args.original_budget:
        env["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"] = "32000"
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        host_port = port.getsockname()[1]
    base = f"http://127.0.0.1:{host_port}"
    query = "?" + urllib.parse.urlencode({"directory": str(host)})
    process = None
    try:
        with (
            (output / "host-stdout.log").open("w") as stdout,
            (output / "host-stderr.log").open("w") as stderr,
        ):
            process = subprocess.Popen(
                [
                    str(ROOT / ".cache/tools/opencode-v1.18.31/opencode"),
                    "serve",
                    "--hostname",
                    "127.0.0.1",
                    "--port",
                    str(host_port),
                ],
                cwd=host,
                env=env,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
            for _ in range(80):
                try:
                    with urllib.request.urlopen(base + "/global/health", timeout=1):
                        break
                except OSError:
                    if process.poll() is not None:
                        raise RuntimeError("Isolated OpenCode exited during startup")
                    time.sleep(0.25)
            else:
                raise RuntimeError("Isolated OpenCode did not become ready")
            target_session = ROOT_SESSION if args.test_handoff else SESSION
            body = {
                "agent": "gnu-radio-block-planner"
                if args.test_handoff
                else "simulation-analyst",
                "model": {"providerID": provider, "modelID": model},
                "parts": [
                    {
                        "type": "text",
                        "text": "Continue the assigned experiment_design stage from the artifacts already read. Submit the single complete experiment; stop after submit. Do not execute or use hardware.",
                    }
                ],
            }
            request = urllib.request.Request(
                base + f"/session/{target_session}/message" + query,
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(
                request, timeout=args.timeout_seconds
            ) as response:
                (output / "final-message.json").write_bytes(response.read())
            with urllib.request.urlopen(
                base + f"/session/{target_session}/message" + query, timeout=30
            ) as response:
                (output / "host-messages.json").write_bytes(response.read())
    finally:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=15)
        server.shutdown()
        assert fingerprints() == before, "Original task artifacts changed during replay"
    summary = {
        "task_id": TASK,
        "session_id": SESSION,
        "isolated": True,
        "original_artifacts_unchanged": True,
        "real_provider_requests": forwarded,
        "requests": requests,
    }
    if args.test_handoff:
        messages = json.loads((output / "host-messages.json").read_text())
        results = [
            json.loads(part["state"]["output"])
            for message in messages
            for part in message["parts"]
            if part.get("tool") == "task"
            and part.get("callID") == "replay_delegate"
            and part.get("state", {}).get("status") == "completed"
        ]
        assert len(results) == 1, "Delegation did not return through the real plugin"
        assert (
            results[0].get("agent_interruption", {}).get("reason")
            == "model_output_limit"
        ), results
        summary["interruption_handoff"] = results[0]
    (output / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, ensure_ascii=False))
    if not any(r["analyst"] for r in requests):
        raise RuntimeError(
            "Native replay did not reach the Analyst model request; inspect saved logs"
        )


if __name__ == "__main__":
    main()
