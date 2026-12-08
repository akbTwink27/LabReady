from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from anyio import CancelScope
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from labs import router as labs_router

FRONTEND_DIR = Path(__file__).resolve().parent / "frontend/.upstream/ui/apps/chat/dist"
MODEL_SERVER = "http://127.0.0.1:8083"
CHAT_ROUTES = {
    "/props": ["GET"],
    "/slots": ["GET"],
    "/models": ["GET"],
    "/models/sse": ["GET"],
    "/tokenize": ["POST"],
    "/v1/models": ["GET"],
    "/v1/chat/completions": ["POST"],
    "/v1/chat/completions/control": ["POST"],
    "/v1/stream": ["GET"],
    "/v1/streams/lookup": ["GET"],
}
REQUEST_HEADERS = ("accept", "authorization", "content-type", "sec-fetch-site")
RESPONSE_HEADERS = ("cache-control", "content-encoding", "content-type", "www-authenticate")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with httpx.AsyncClient(
        base_url=MODEL_SERVER, timeout=httpx.Timeout(120, connect=5), trust_env=False
    ) as client:
        app.state.model_client = client
        yield


app = FastAPI(title="Local LLM Lab", lifespan=lifespan)
app.include_router(labs_router)


@app.get("/health")
@app.get("/api/labs/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


async def model_body(upstream: httpx.Response) -> AsyncIterator[bytes]:
    try:
        # Keep each SSE chunk available as soon as the model sends it.
        async for chunk in upstream.aiter_raw():
            yield chunk
    finally:
        with CancelScope(shield=True):
            await upstream.aclose()


async def proxy_chat(request: Request) -> StreamingResponse:
    client: httpx.AsyncClient = request.app.state.model_client
    headers = {
        name: request.headers[name] for name in REQUEST_HEADERS if name in request.headers
    }
    headers["accept-encoding"] = "identity"
    upstream_request = client.build_request(
        request.method,
        request.url.path,
        params=request.query_params.multi_items(),
        headers=headers,
        content=await request.body(),
    )
    try:
        upstream = await client.send(upstream_request, stream=True)
    except httpx.RequestError as exc:
        raise HTTPException(502, "Local model server is unavailable") from exc

    return StreamingResponse(
        model_body(upstream),
        status_code=upstream.status_code,
        headers={
            name: upstream.headers[name] for name in RESPONSE_HEADERS if name in upstream.headers
        },
    )


for path, methods in CHAT_ROUTES.items():
    app.add_api_route(path, proxy_chat, methods=methods, include_in_schema=False)


class ChatFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if path in {".", "index.html", "service-worker.js"}:
            response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
            response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if Path(path).parts[:2] != ("_app", "immutable"):
            response.headers["Cache-Control"] = "no-cache"
        return response


if (FRONTEND_DIR / "index.html").is_file():
    # The hash router handles page addresses after the browser loads index.html.
    app.mount("/", ChatFiles(directory=FRONTEND_DIR, html=True), name="frontend")
