import asyncio
import ipaddress
import json
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.models import Telemetry
from backend.state import State, TelemetryConflict

WEB = Path(__file__).resolve().parent.parent / "web"
MAX_BODY = 1024 * 1024


async def event_stream(state):
    while True:
        view = state.overview(now=time.time(), monotonic=time.monotonic())
        yield f"event: overview\ndata: {json.dumps(view, ensure_ascii=False)}\n\n"
        await asyncio.sleep(1)


def create_app(ingest_token: str):
    if len(ingest_token) < 32 or not ingest_token.isascii():
        raise ValueError("A random ASCII ingest token of at least 32 characters is required")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])
    state = State()
    app.state.monitor = state
    app.state.stream_count = 0

    @app.middleware("http")
    async def local_only(request, call_next):
        try:
            local = ipaddress.ip_address(request.client.host).is_loopback
        except (ValueError, AttributeError):
            local = False
        if not local:
            response = JSONResponse({"error": "prototype_is_loopback_only"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    async def index():
        return FileResponse(WEB / "index.html")

    @app.get("/static/{name}")
    async def asset(name: str):
        if name not in {"app.js", "style.css"}:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return FileResponse(WEB / name)

    @app.get("/api/overview")
    async def overview():
        return state.overview(now=time.time(), monotonic=time.monotonic())

    @app.get("/events")
    async def events():
        if app.state.stream_count >= 8:
            return JSONResponse({"error": "stream_limit"}, status_code=429)
        app.state.stream_count += 1

        async def stream():
            try:
                async for event in event_stream(state):
                    yield event
            finally:
                app.state.stream_count -= 1

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    @app.post("/internal/telemetry")
    async def telemetry(request: Request):
        authorization = request.headers.get("authorization", "")
        if not authorization.isascii() or not secrets.compare_digest(
            authorization, f"Bearer {ingest_token}"
        ):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY:
                return JSONResponse({"error": "payload_too_large"}, status_code=413)
        try:
            packet = Telemetry.model_validate_json(bytes(body))
        except ValidationError:
            return JSONResponse({"error": "invalid_telemetry"}, status_code=422)
        try:
            state.apply(packet, now=time.time(), monotonic=time.monotonic())
        except TelemetryConflict as error:
            return JSONResponse({"error": str(error), "resync_required": True}, status_code=409)
        return JSONResponse({"accepted": True, "sequence": state.sequence}, status_code=202)

    return app
