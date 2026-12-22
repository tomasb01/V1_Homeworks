"""The web page: one text field, three buttons, an answer that appears while the agent writes it.

    uv run python -m app.server          # http://127.0.0.1:8000

The button decides which agent runs (see app/runner.py). The answer is sent as one JSON event per line.
"""

import asyncio
import json
import os
import warnings
from pathlib import Path

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route

from app import order_table, runner

STATIC = Path(__file__).resolve().parent / "static"
load_dotenv(runner.PROJECT / ".env")                 # ANTHROPIC_API_KEY lives in .env, which is not in git
MAX_PARALLEL_RUNS = 3


def create_app(run_agent=runner.run_agent, fetch_order=order_table.fetch_order) -> Starlette:
    slots = asyncio.Semaphore(MAX_PARALLEL_RUNS)

    async def index(_: Request):
        return FileResponse(STATIC / "index.html")

    async def agents(_: Request):
        return JSONResponse([{"button": k, "label": v["label"], "agent": v["name"]} for k, v in runner.AGENTS.items()])

    async def run(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Neplatný požadavek."}, status_code=400)
        button, prompt = str(body.get("button", "")), str(body.get("prompt", ""))
        session_id = str(body.get("session_id") or "") or None

        async def events():
            if slots.locked():
                yield json.dumps({"type": "error", "message": "Právě běží několik agentů. Zkuste to za chvíli."}) + "\n"
                return
            async with slots:
                async for event in run_agent(button, prompt, session_id=session_id):
                    yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    async def order(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Neplatný požadavek."}, status_code=400)
        if slots.locked():
            return JSONResponse({"error": "Právě běží několik agentů. Zkuste to za chvíli."})
        async with slots:
            return JSONResponse(await fetch_order(str(body.get("week_start", ""))))

    async def healthz(_: Request):
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/", index), Route("/api/agents", agents), Route("/api/run", run, methods=["POST"]),
                             Route("/api/order", order, methods=["POST"]),
                             Route("/healthz", healthz)])


app = create_app()

if __name__ == "__main__":
    import uvicorn

    warnings.simplefilter("ignore")
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")), log_level="warning")
