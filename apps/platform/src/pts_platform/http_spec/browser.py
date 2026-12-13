"""Static browser entry points for HTTP authoring."""

from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from starlette.responses import FileResponse

_ASSETS = Path(__file__).with_name("browser_assets")
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

http_debug_browser = APIRouter(prefix="/http-request-debug", include_in_schema=False)


@http_debug_browser.get("")
async def debug_page() -> FileResponse:
    return FileResponse(_ASSETS / "index.html", media_type="text/html", headers=_HEADERS)


@http_debug_browser.get("/assets/{asset}")
async def debug_asset(asset: Literal["debug.js", "debug.css"]) -> FileResponse:
    media_type = "text/javascript" if asset == "debug.js" else "text/css"
    return FileResponse(_ASSETS / asset, media_type=media_type, headers=_HEADERS)


http_scenario_browser = APIRouter(include_in_schema=False)


@http_scenario_browser.get("/projects/{project_id}/http-scenario-drafts")
async def scenario_page() -> FileResponse:
    return FileResponse(_ASSETS / "scenario.html", media_type="text/html", headers=_HEADERS)


@http_scenario_browser.get("/http-scenario-drafts/assets/{asset}")
async def scenario_asset(asset: Literal["scenario.js", "debug.css"]) -> FileResponse:
    media_type = "text/javascript" if asset == "scenario.js" else "text/css"
    return FileResponse(_ASSETS / asset, media_type=media_type, headers=_HEADERS)
