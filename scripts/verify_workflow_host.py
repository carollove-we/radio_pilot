"""Real OpenCode host + deterministic local provider. This is NOT a real-model E2E.

Runs skill discovery and a native skill tool call, without GNU Radio or hardware.
"""

import json
import os
import re
import sqlite3
import subprocess
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT / ".cache/tools/opencode-v1.18.31/opencode"


def main():
    seen = {"listed": False, "loaded": False, "status": False, "updated": False}

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tools = [t.get("function", {}).get("name") for t in body.get("tools", [])]
            loaded = any(
                m.get("role") == "tool"
                and "gnu-radio-workflow" in str(m.get("content"))
                and "Default work and responsibilities" in str(m.get("content"))
                for m in body["messages"]
            )
            seen["listed"] |= "skill" in tools
            seen["loaded"] |= loaded
            status_read = any(
                m.get("role") == "tool"
                and "recommended_next_step" in str(m.get("content"))
                for m in body["messages"]
            )
            seen["status"] |= status_read
            change = any(
                m.get("role") == "user" and "96 kHz" in str(m.get("content"))
                for m in body["messages"]
            )
            name = None
            if "skill" in tools and not loaded:
                name, arguments = "skill", {"name": "gnu-radio-workflow"}
            elif "gnu-radio-workflow_status" in tools and not status_read:
                identity = re.search(
                    r"Verified artifact_task_id=(task-[0-9a-f]{16})",
                    "\n".join(
                        str(m.get("content", ""))
                        for m in body["messages"]
                        if m.get("role") == "system"
                    ),
                )
                if identity is None:
                    raise RuntimeError(
                        "Host did not expose the verified task ID during initial planning"
                    )
                name, arguments = "gnu-radio-workflow_status", {
                    "task_id": identity.group(1)
                }
            elif change and not seen["updated"]:
                state = next(
                    (root / ".cache/gnu-radio-agent/runs").glob("task-*"), None
                )
                if state is None:
                    raise RuntimeError(
                        "Host did not capture a trusted task in the isolated worktree"
                    )
                spec = json.loads((state / "task-spec.json").read_text())
                conversation = json.loads((state / "conversation.json").read_text())
                name = "gnu-radio-workflow_update_requirements"
                arguments = {
                    "task_id": state.name,
                    "expected_task_spec_id": spec["task_spec_id"],
                    "source_message_ids": [conversation["messages"][-1]["message_id"]],
                }
                seen["updated"] = True
            if name:
                delta = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_" + name,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            else:
                delta, finish = (
                    {
                        "role": "assistant",
                        "content": "Host workflow interaction verified.",
                    },
                    "stop",
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for part in (delta, {}):
                event = {
                    "id": "probe",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "fixture",
                    "choices": [
                        {
                            "index": 0,
                            "delta": part,
                            "finish_reason": finish if not part else None,
                        }
                    ],
                }
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    with tempfile.TemporaryDirectory(prefix="gra-host-") as tmp:
        root = Path(tmp)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        # Isolated host state, same project skills/plugins/tools and Python code.
        shutil.copytree(
            ROOT / ".opencode",
            root / ".opencode",
            ignore=shutil.ignore_patterns("node_modules", "package-lock.json"),
        )
        (root / ".opencode/node_modules").symlink_to(
            ROOT / ".opencode/node_modules", target_is_directory=True
        )
        for name in (".venv", "src"):
            (root / name).symlink_to(ROOT / name, target_is_directory=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        config = {
            "$schema": "https://opencode.ai/config.json",
            "default_agent": "gnu-radio-block-planner",
            "share": "disabled",
            "permission": {"*": "deny", "invalid": "allow"},
            "provider": {
                "workflow-probe": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Workflow fixture",
                    "options": {
                        "baseURL": f"http://127.0.0.1:{server.server_port}/v1",
                        "apiKey": "local-test",
                    },
                    "models": {"fixture": {"name": "Fixture"}},
                }
            },
            "enabled_providers": ["workflow-probe"],
            "model": "workflow-probe/fixture",
            "small_model": "workflow-probe/fixture",
        }
        (root / "opencode.json").write_text(json.dumps(config))
        env = {
            **os.environ,
            "PWD": str(root),
            "GRA_ROOT": str(root),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "OPENCODE_CONFIG_CONTENT": json.dumps(config),
        }
        try:
            discovered = subprocess.run(
                [str(BINARY), "debug", "skill"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=40,
                check=True,
            )
            assert any(
                s["name"] == "gnu-radio-workflow" for s in json.loads(discovered.stdout)
            )
            config_probe = subprocess.run(
                [str(BINARY), "debug", "config"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=40,
                check=True,
            )
            resolved = json.loads(config_probe.stdout)
            if not any(
                "trusted-task-spec" in str(p) for p in resolved.get("plugin", [])
            ):
                raise RuntimeError(
                    "Project plugin is missing from resolved config: "
                    + str(resolved.get("plugin"))
                )
            result = subprocess.run(
                [
                    str(BINARY),
                    "run",
                    "--dir",
                    str(root),
                    "--model",
                    "workflow-probe/fixture",
                    "--format",
                    "json",
                    "--agent",
                    "gnu-radio-block-planner",
                    "Design a software DSP experiment at 48 kHz. Load the skill and read status only.",
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=55,
            )
            if result.returncode or not all(
                seen[k] for k in ("listed", "loaded", "status")
            ):
                raise RuntimeError(
                    f"Host probe failed: {seen}\n{result.stderr[-3000:]}\n{result.stdout[-3000:]}"
                )
            state = next((root / ".cache/gnu-radio-agent/runs").glob("task-*"))
            baseline = json.loads((state / "task-spec.json").read_text())
            with sqlite3.connect(root / "data/opencode/opencode.db") as database:
                native_title = database.execute(
                    "SELECT title FROM session WHERE id=?", (baseline["source_session_id"],)
                ).fetchone()[0]
            assert native_title == "Host workflow interaction verified.", native_title
            for message in (
                "Why did it fail? Explain only.",
                "Continue, but change sample rate to 96 kHz.",
            ):
                continued = subprocess.run(
                    [
                        str(BINARY),
                        "run",
                        "--dir",
                        str(root),
                        "--model",
                        "workflow-probe/fixture",
                        "--format",
                        "json",
                        "--agent",
                        "gnu-radio-block-planner",
                        "--session",
                        baseline["source_session_id"],
                        message,
                    ],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=55,
                )
                if continued.returncode:
                    raise RuntimeError(
                        continued.stderr[-2000:] + continued.stdout[-2000:]
                    )
                current = json.loads((state / "task-spec.json").read_text())
                if "Explain only" in message:
                    assert current == baseline, "Ordinary chat changed TaskSpec"
                else:
                    assert current["parent_task_spec_id"] == baseline["task_spec_id"], (
                        "Explicit tool did not update requirements"
                    )
                    assert len(current["messages"]) == 2, (
                        "Ordinary chat became a requirement"
                    )
            assert all(seen.values()), seen
            print(
                json.dumps(
                    {
                        "opencode": "1.18.31",
                        "discovered": True,
                        "native_skill_tool_listed": seen["listed"],
                        "skill_body_loaded": seen["loaded"],
                        "workflow_status_called": seen["status"],
                        "planning_task_id_exposed": True,
                        "native_automatic_title": native_title,
                        "chat_preserved_task_spec": True,
                        "explicit_requirement_tool_updated": seen["updated"],
                        "provider": "deterministic local fixture",
                        "real_model": False,
                    }
                )
            )
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
