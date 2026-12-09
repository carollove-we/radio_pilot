import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from gnu_radio_review.designs import DesignStore

from .api import allowed_origin, routes
from .artifacts import Artifacts
from .errors import WebError
from .events import Events
from .graph import GraphService
from .opencode import OpenCode
from .repository import Repository
from .runtime import Runtime
from .settings import Settings
from .tasks import Tasks


def create_app(settings=None, bridge_factory=OpenCode):
    settings = settings or Settings.load()
    repository = Repository(settings.database)
    artifacts = Artifacts(settings)
    graph = GraphService(artifacts, repository)
    events = Events()
    bridge = bridge_factory(settings, events, repository)
    tasks = Tasks(settings, repository, artifacts, graph, bridge, events)
    bridge.refresh = tasks.refresh
    jobs = set()

    def spawn(coroutine):
        job = asyncio.create_task(coroutine)
        jobs.add(job)
        job.add_done_callback(jobs.discard)
        return job

    async def observe_artifacts():
        signatures = {}
        while True:
            # Stat formal JSON only. mtimes trigger reconciliation; persisted source
            # IDs and timestamps determine activity, never the observation time.
            for project in repository.list():
                task_id = project["task_id"]
                try:
                    owner = artifacts.state(task_id)
                    design_id = DesignStore(owner).design_id()
                    watched = [task_id, *([design_id] if design_id else [])]
                    signature = ()
                    for identity in watched:
                        signature += (
                            identity,
                            await asyncio.to_thread(
                                tasks.activity_evidence.signature, identity
                            ),
                        )
                        state = artifacts.state(identity)
                        signature += tuple(
                            (identity, name, (state / name).stat().st_mtime_ns)
                            for name in (
                                "active-ir.json",
                                "task-spec.json",
                                "design-binding.json",
                                "designs.json",
                            )
                            if (state / name).is_file()
                            and not (state / name).is_symlink()
                        )
                    if signatures.get(task_id) != signature:
                        await asyncio.to_thread(tasks.reconcile_artifacts, task_id)
                        signatures[task_id] = signature
                        await tasks.refresh(task_id)
                except (OSError, ValueError, WebError) as error:
                    events.publish(task_id, "blocked", error=str(error))
            await asyncio.sleep(3)

    @asynccontextmanager
    async def lifespan(app):
        events.loop = asyncio.get_running_loop()
        tasks.discover()
        for project in repository.list():
            try:
                await asyncio.to_thread(tasks.reconcile_artifacts, project["task_id"])
            except (OSError, ValueError, WebError):
                # One corrupt project must not prevent other projects from starting.
                continue
        spawn(bridge.monitor())
        spawn(observe_artifacts())
        yield
        for job in tuple(jobs):
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await bridge.close()

    app = FastAPI(
        title="GNU Radio Open Agent WebUI", version="0.1.0", lifespan=lifespan
    )
    app.state.tasks, app.state.events = tasks, events
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @app.middleware("http")
    async def origin_guard(request: Request, call_next):
        origin = request.headers.get("origin")
        if not allowed_origin(origin, request.headers.get("host")):
            return JSONResponse(
                WebError("ORIGIN_REJECTED", "Untrusted browser origin", 403).payload(),
                status_code=403,
            )
        return await call_next(request)

    @app.exception_handler(WebError)
    async def web_error(request, error):
        return JSONResponse(error.payload(), status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def request_error(request, error):
        return JSONResponse(
            WebError(
                "INVALID_REQUEST",
                "Request failed validation",
                errors=[
                    {"loc": list(e["loc"]), "message": e["msg"]} for e in error.errors()
                ],
            ).payload(),
            status_code=422,
        )

    @app.exception_handler(ValueError)
    async def gate_error(request, error):
        return JSONResponse(
            WebError(
                getattr(error, "code", "GATE_REJECTED"),
                str(error),
                410 if getattr(error, "code", None) == "RUN_EXPIRED" else 409,
            ).payload(),
            status_code=410 if getattr(error, "code", None) == "RUN_EXPIRED" else 409,
        )

    @app.exception_handler(OSError)
    async def artifact_error(request, error):
        return JSONResponse(
            WebError("ARTIFACT_UNAVAILABLE", str(error), 409).payload(), status_code=409
        )

    @app.exception_handler(RuntimeError)
    async def runtime_error(request, error):
        return JSONResponse(
            WebError("RUNTIME_BLOCKED", str(error), 409).payload(), status_code=409
        )

    app.include_router(routes(tasks, Runtime(tasks), spawn))
    dist = settings.root / "frontend/dist"
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/")
    async def index():
        if (dist / "index.html").exists():
            return FileResponse(
                dist / "index.html",
                headers={"Cache-Control": "no-cache"},
            )
        return JSONResponse(
            {
                "code": "FRONTEND_NOT_BUILT",
                "message": "Run cd frontend && pnpm install && pnpm build",
            },
            status_code=503,
        )

    return app
