"""Local control surface for a persistent Intentide subject."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .domain import MAX_HUMAN_DIRECTION_CHARS
from .runtime import Runtime
from .store import ConflictError


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)


class Control(BaseModel):
    command: str


class Direction(BaseModel):
    text: str = Field(max_length=MAX_HUMAN_DIRECTION_CHARS, strict=True)
    expected_version: int = Field(ge=0, strict=True)


def create_app(runtime: Runtime, *, start_awake: bool = False,
               allowed_hosts: list[str] | None = None,
               static_dir: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await runtime.start()
        if start_awake:
            await runtime.control("resume")
        try:
            yield
        finally:
            try:
                await runtime.shutdown()
            finally:
                close = getattr(runtime.provider, "aclose", None)
                if close:
                    await close()

    app = FastAPI(title="Intentide", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts or ["localhost", "127.0.0.1", "[::1]"])

    @app.middleware("http")
    async def local_control(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin:
            origin_url = urlsplit(origin)
            if origin_url.scheme not in {"http", "https"} or origin_url.netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Use the Intentide origin for this request."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/state")
    async def state():
        return runtime.snapshot()

    @app.get("/api/events")
    async def events(after: int = Query(0, ge=0), before: int | None = Query(None, ge=1),
                     limit: int = Query(100, ge=1, le=1000)):
        if before is not None:
            if after:
                raise HTTPException(422, "Choose one history cursor at a time.")
            return {"events": runtime.store.events_before(before=before, limit=limit)}
        return {"events": runtime.store.events(after=after, limit=limit)}

    @app.get("/api/actions/{identity}")
    async def action(identity: str):
        record = runtime.store.action(identity)
        if record is None:
            raise HTTPException(404, "This action is not in the workspace history.")
        return record

    @app.post("/api/message")
    async def message(body: Message):
        try:
            return await runtime.message(body.text)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/control")
    async def control(body: Control):
        try:
            return await runtime.control(body.command)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/direction")
    async def direction(body: Direction):
        try:
            return await runtime.direction(body.text, body.expected_version)
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/health")
    async def health():
        running = runtime.snapshot()["runtime_running"]
        return JSONResponse({"status": "running" if running else "stopped"}, status_code=200 if running else 503)

    @app.get("/api/material")
    async def material(path: str, offset: int = Query(0, ge=0), limit: int = Query(16000, ge=1, le=16000)):
        try:
            return await runtime.executor.execute("read_file", {"path": path, "offset": offset, "limit": limit})
        except (ValueError, OSError) as exc:
            raise HTTPException(404, "This material is not available in the workspace.") from exc

    @app.get("/api/materials")
    async def materials(path: str = ".", after: str | None = Query(None, max_length=4096),
                        limit: int = Query(100, ge=1, le=200)):
        try:
            return await runtime.executor.execute("list_files", {"path": path, "after": after, "limit": limit})
        except (ValueError, OSError) as exc:
            raise HTTPException(404, "This directory is not available in the workspace.") from exc

    packaged = Path(__file__).parent / "static"
    development = Path(__file__).parents[2] / "web" / "intentide-dist"
    static = static_dir
    if static is None:
        static = packaged if (packaged / "intentide.html").is_file() else development
    if (static / "intentide.html").is_file():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        async def home():
            return FileResponse(static / "intentide.html")

    return app
