"""Real OpenCode host + deterministic local provider. This is NOT a real-model E2E.

Runs skill discovery and a native skill tool call, without GNU Radio or hardware.
"""

import argparse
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--audit-tool-errors", action="store_true",
        help="Inject historical invalid calls into the isolated real host; verify schemas and rejection paths, not model reasoning.",
    )
    parser.add_argument("--contract-ref", help="Audit json-schema.ts from a historical commit SHA in the isolated copy.")
    args = parser.parse_args()
    if args.contract_ref and (not args.audit_tool_errors or not re.fullmatch(r"[0-9a-f]{7,40}", args.contract_ref)):
        parser.error("--contract-ref requires --audit-tool-errors and a commit SHA")
    seen = {"listed": False, "loaded": False, "status": False, "updated": False, "created": False, "selected": False}
    contracts = {}
    injected = []
    call_number = 0
    fault_cases = [
        ("gnu-radio-workflow_status", {"task_id": "task-0000000000000000"}, "verified root session"),
        ("gnu-radio-workflow_status", {}, "task_id"),
        ("webfetch", {"url": "file:///tmp/not-a-network-source", "format": "text"}, "HTTP(S)"),
        ("gnu-radio-compile_get", {}, "unavailable during planning"),
        ("task", {"task_id": "task-0000000000000000"}, "description"),
    ]

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            nonlocal call_number
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tools = [t.get("function", {}).get("name") for t in body.get("tools", [])]
            if "gnu-radio-workflow_status" in tools:
                definitions = {t["function"]["name"]: t["function"]["parameters"] for t in body["tools"]}
                contracts.update({
                    "native_task_required": definitions["task"].get("required", []),
                    "workflow_status_required": definitions["gnu-radio-workflow_status"].get("required", []),
                    "compile_get_required": definitions["gnu-radio-compile_get"].get("required", []),
                    "compile_get_properties": list(definitions["gnu-radio-compile_get"].get("properties", {})),
                })
                contracts["native_task_schema_correct"] = {"description", "prompt", "subagent_type"} <= set(contracts["native_task_required"])
                if not args.contract_ref:
                    assert contracts["native_task_schema_correct"], contracts
                assert contracts["workflow_status_required"] == ["task_id"], contracts
                assert not contracts["compile_get_properties"], contracts
                assert not any("dsp-experiment_core_" in name for name in definitions)
                if "gnu-radio-dsp-experiment_submit" in definitions:
                    assert "dsp-experiment/v3" in json.dumps(definitions["gnu-radio-dsp-experiment_submit"])
                    assert '"core_id"' not in json.dumps(definitions["gnu-radio-dsp-experiment_submit"])
            loaded = any(
                m.get("role") == "tool"
                and "gnu-radio-workflow" in str(m.get("content"))
                and ("Conversation history is separate" in str(m.get("content")) or "Default work and responsibilities" in str(m.get("content")))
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
            elif args.audit_tool_errors and "gnu-radio-workflow_status" in tools and len(injected) < len(fault_cases):
                name, arguments, _ = fault_cases[len(injected)]
                injected.append(name)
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
            elif "gnu-radio-workflow_design_create" in tools:
                states = root / ".cache/gnu-radio-agent/runs"
                conversation_state = next((p for p in states.glob("task-*") if (p / "conversation.json").exists()), None)
                conversation = json.loads((conversation_state / "conversation.json").read_text())
                latest = conversation["messages"][-1]
                catalog = json.loads((conversation_state / "designs.json").read_text()) if (conversation_state / "designs.json").exists() else {"active_design_id": None, "designs": []}
                active = catalog["active_design_id"] or conversation_state.name
                request = latest["text"]
                if "Design a finite file converter" in request and not seen["created"]:
                    if not any(m.get("role") == "tool" and '"conversation"' in str(m.get("content")) and request.strip('"') in str(m.get("content")) for m in body["messages"]):
                        name, arguments = "gnu-radio-context_read", {"task_id": active, "scope": "task"}
                    else:
                        name, arguments = "gnu-radio-workflow_design_create", {
                            "task_id": active, "title": "File converter", "summary": "Finite offline file conversion at the selected rate.", "expected_active_design_id": None,
                            "requirements": [
                                {"id": "goal", "text": "Convert a finite input file offline.", "sources": [{"source_kind": "user_message", "source_ref": latest["message_id"]}]},
                                {"id": "sample_rate", "text": "48 kHz", "sources": [{"source_kind": "user_message", "source_ref": latest["message_id"]}]},
                            ],
                        }
                        seen["created"] = True
                elif change and not seen["updated"]:
                    state = states / active
                    spec = json.loads((state / "task-spec.json").read_text())
                    name, arguments = "gnu-radio-workflow_design_requirements", {
                        "task_id": active, "expected_task_spec_id": spec["task_spec_id"], "summary": spec["summary"],
                        "expected_epoch": json.loads((state / "task-epoch.json").read_text())["epoch"],
                        "requirements": [spec["requirements"][0], {
                            "id": "sample_rate", "text": "96 kHz", "sources": [{"source_kind": "user_message", "source_ref": latest["message_id"]}],
                        }],
                    }
                    seen["updated"] = True
                elif "Separately design an FM receiver" in request and len(catalog["designs"]) == 1:
                    name, arguments = "gnu-radio-workflow_design_create", {
                        "task_id": active, "title": "FM receiver", "summary": "Independent FM receiver.", "expected_active_design_id": active,
                        "requirements": [{"id": "goal", "text": "Receive frequency-modulated signals.", "sources": [{"source_kind": "user_message", "source_ref": latest["message_id"]}]}],
                    }
                elif "Continue the first design" in request and not seen["selected"]:
                    name, arguments = "gnu-radio-workflow_design_select", {
                        "task_id": active, "design_id": catalog["designs"][0]["design_id"], "expected_active_design_id": active,
                    }
                    seen["selected"] = True
            if name:
                call_number += 1
                delta = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_" + name + "_" + str(call_number),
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
        # Host state must not enter its own Git snapshots on every tool turn.
        (root / ".gitignore").write_text("data/\nstate/\ncache/\n.cache/\n.venv/\n.opencode/node_modules/\n")
        # Isolated host state, same project skills/plugins/tools and Python code.
        shutil.copytree(
            ROOT / ".opencode",
            root / ".opencode",
            ignore=shutil.ignore_patterns("node_modules", "package-lock.json"),
        )
        if args.contract_ref:
            (root / ".opencode/lib/json-schema.ts").write_bytes(subprocess.check_output(
                ["git", "show", args.contract_ref + ":.opencode/lib/json-schema.ts"], cwd=ROOT,
            ))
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
                    "hello",
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=90 if args.audit_tool_errors else 55,
            )
            if result.returncode or not all(
                seen[k] for k in ("listed", "loaded", "status")
            ):
                raise RuntimeError(
                    f"Host probe failed: {seen}\n{result.stderr[-3000:]}\n{result.stdout[-3000:]}"
                )
            state = next(p for p in (root / ".cache/gnu-radio-agent/runs").glob("task-*") if (p / "conversation.json").exists())
            audit = []
            if args.audit_tool_errors:
                events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                calls = [event["part"] for event in events if event.get("type") == "tool_use"]
                for tool, arguments, expected_error in fault_cases:
                    matches = [part for part in calls if part.get("tool") == tool and part["state"].get("input") == arguments and part["state"].get("status") == "error"]
                    assert len(matches) == 1, (tool, matches)
                    error = matches[0]["state"]["error"]
                    assert expected_error in error, (tool, error)
                    audit.append({"tool": tool, "input": arguments, "rejected": True, "error": error})
                assert not (state / "active-ir.json").exists()
                assert not any(state.rglob("*.lifecycle.json")), "Invalid calls started execution"
            conversation = json.loads((state / "conversation.json").read_text())
            session_id = conversation["source_session_id"]
            assert not (state / "task-spec.json").exists(), "Greeting became a requirement"
            with sqlite3.connect(root / "data/opencode/opencode.db") as database:
                native_title = database.execute("SELECT title FROM session WHERE id=?", (session_id,)).fetchone()[0]
            assert native_title == "Host workflow interaction verified.", native_title
            first_spec = None
            for message in (
                "Why did it fail? Explain only.",
                "Design a finite file converter at 48 kHz.",
                "Why this rate? Explain only.",
                "Continue, but change sample rate to 96 kHz.",
                "Separately design an FM receiver.",
                "Continue the first design.",
            ):
                continued = subprocess.run(
                    [str(BINARY), "run", "--dir", str(root), "--model", "workflow-probe/fixture",
                     "--format", "json", "--agent", "gnu-radio-block-planner", "--session", session_id, message],
                    cwd=root, env=env, capture_output=True, text=True, timeout=55,
                )
                if continued.returncode:
                    raise RuntimeError(continued.stderr[-2000:] + continued.stdout[-2000:])
                catalog = json.loads((state / "designs.json").read_text()) if (state / "designs.json").exists() else None
                if not catalog:
                    assert "Explain only" in message and not (state / "task-spec.json").exists()
                    continue
                selected = state.parent / catalog["active_design_id"]
                current = json.loads((selected / "task-spec.json").read_text())
                if message.startswith("Design a finite"):
                    first_spec = current
                    assert "hello" not in json.dumps(current)
                elif message.startswith("Why this"):
                    assert current == first_spec, "Question changed requirements"
                elif "96 kHz" in message:
                    assert current["task_spec_id"] != first_spec["task_spec_id"]
                    assert "48 kHz" not in json.dumps(current)
                    assert not (selected / "task-specs").exists(), "Design history was retained"
                    first_spec = current
                elif message.startswith("Separately"):
                    assert len(catalog["designs"]) == 2
                    assert "96 kHz" not in json.dumps(current)
                    original = state.parent / catalog["designs"][0]["design_id"]
                    assert json.loads((original / "task-spec.json").read_text()) == first_spec
                else:
                    assert current == first_spec, "Selecting a design changed requirements"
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
                        "greeting_created_no_task_spec": True,
                        "independent_designs": 2,
                        "only_latest_requirements": True,
                        "design_switch_preserved_requirements": True,
                        "explicit_requirement_tool_updated": seen["updated"],
                        "provider": "deterministic local fixture",
                        "real_model": False,
                        "model_visible_contracts": contracts,
                        "contract_source": args.contract_ref or "working_tree",
                        **({"injected_error_replay": audit, "invalid_calls_started_execution": False} if args.audit_tool_errors else {}),
                    }
                )
            )
        except subprocess.TimeoutExpired as error:
            Path("/tmp/gnu-design-host-timeout.jsonl").write_bytes(error.stdout or b"")
            Path("/tmp/gnu-design-host-timeout.stderr").write_bytes(error.stderr or b"")
            raise
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
