"""Start the local services used by the desktop window."""

import os
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx

from gnu_radio_artifacts.process import finish, launch
from gnu_radio_flowgraph_ir.paths import project_python

LOCAL_HOST = "127.0.0.1"
OPENCODE_PORT = 4096
WEB_PORT = 8010
STARTUP_TIMEOUT = 45


def start_service(stack, command, log_path, env, **kwargs):
    with log_path.open("w", encoding="utf-8") as log:
        process = launch(
            command, cwd=env["GRA_ROOT"], env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, **kwargs,
        )
    stack.callback(finish, process)
    return process


def wait_for_service(client, url, ready, process, log_path, stopping, *, auth=None):
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while not stopping():
        if process.poll() is not None:
            raise RuntimeError(f"Service exited during startup. See {log_path}")
        try:
            response = client.get(url, auth=auth)
            response.raise_for_status()
            if ready(response.json()):
                return
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Service did not become ready at {url}. See {log_path}")
        time.sleep(0.1)
    raise KeyboardInterrupt


def opencode_healthy(payload):
    return isinstance(payload, dict) and payload.get("healthy") is True


def query_active_tasks(url: str) -> dict[str, int] | None:
    """Return active task counts from the local WebUI, or None if unavailable."""
    try:
        with httpx.Client(timeout=0.4, trust_env=False) as client:
            response = client.get(url.rstrip("/") + "/api/health")
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    active = payload.get("active") if isinstance(payload, dict) else None
    if not isinstance(active, dict):
        return None
    result = {}
    for key in ("agents", "flowgraphs", "experiments"):
        value = active.get(key, 0)
        result[key] = value if isinstance(value, int) and value > 0 else 0
    return result


def _report_status(callback, message: str):
    if callback is not None:
        callback(message)


def ensure_opencode(stack, client, root, cache, env, stopping, on_status=None):
    configured = env.get("GRA_OPENCODE_URL")
    if configured:
        return configured

    _report_status(on_status, "正在检查 OpenCode 服务…")
    url = f"http://{LOCAL_HOST}:{OPENCODE_PORT}"
    health = url + "/global/health"
    password = env.get("OPENCODE_SERVER_PASSWORD")
    auth = (env.get("OPENCODE_SERVER_USERNAME", "opencode"), password) if password else None
    try:
        response = client.get(health, auth=auth)
    except httpx.ConnectError:
        pass  # No server is listening on the default address.
    except httpx.RequestError as error:
        raise RuntimeError(f"Cannot check OpenCode at {url}: {error}") from error
    else:
        if response.is_success:
            try:
                if opencode_healthy(response.json()):
                    return url
            except ValueError:
                pass
        raise RuntimeError(f"{url} is occupied or OpenCode authentication failed.")

    _report_status(on_status, "正在启动 OpenCode 服务…")
    binary = env.get("OPENCODE") or str(root / ".cache/tools/opencode-v1.18.31/opencode")
    log = cache / "opencode.log"
    try:
        process = start_service(
            stack, [binary, "serve", "--hostname", LOCAL_HOST, "--port", str(OPENCODE_PORT)],
            log, {
                **env,
                "OPENCODE_ENABLE_QUESTION_TOOL": "1",
                "OPENCODE_ENABLE_EXA": "1",
                **{
                    f"XDG_{key}_HOME": str(root / ".cache" / f"opencode-{folder}")
                    for key, folder in (("DATA", "data"), ("STATE", "state"), ("CACHE", "cache"))
                },
            },
        )
    except OSError as error:
        raise RuntimeError(f"Cannot launch OpenCode at {binary}. Set OPENCODE to its executable.") from error
    wait_for_service(client, health, opencode_healthy, process, log, stopping, auth=auth)
    return url


@contextmanager
def desktop_services(root: Path, stopping, on_status=None):
    """Bind the WebUI before starting it and clean up only services we launch."""
    cache = root / ".cache/radio-pilot"
    cache.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ, "GRA_ROOT": str(root),
        "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1",
    }
    with ExitStack() as stack, httpx.Client(timeout=0.5, trust_env=False) as client:
        _report_status(on_status, "正在绑定本地端口…")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind((LOCAL_HOST, WEB_PORT))
                listener.listen()
            except OSError as error:
                raise RuntimeError(f"Cannot bind the desktop WebUI to {LOCAL_HOST}:{WEB_PORT}: {error}") from error
            url = f"http://{LOCAL_HOST}:{listener.getsockname()[1]}"
            env["GRA_WEB_URL"] = url
            env["GRA_OPENCODE_URL"] = ensure_opencode(
                stack, client, root, cache, env, stopping, on_status=on_status
            )
            _report_status(on_status, "正在启动 Radio Pilot Web 后端…")
            fd = listener.fileno()
            log = cache / "web.log"
            process = start_service(
                stack, [project_python(), "-m", "gnu_radio_web.main", "--fd", str(fd)],
                log, env, pass_fds=(fd,),
            )
        _report_status(on_status, "正在等待本机服务就绪…")
        wait_for_service(
            client, url + "/api/health",
            lambda payload: isinstance(payload, dict) and payload.get("status") == "ok",
            process, log, stopping,
        )
        yield url, process
