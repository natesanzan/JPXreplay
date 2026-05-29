"""FastAPI app entrypoint for the replay/inspection webapp."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .routes import calibrate as calibrate_routes
from .routes import decision as decision_routes
from .routes import marking as marking_routes
from .routes import markout as markout_routes
from .routes import market_quality as market_quality_routes
from .routes import opportunity as opportunity_routes
from .routes import pilot as pilot_routes
from .routes import pmm as pmm_routes
from .routes import pmm_margin as pmm_margin_routes
from .routes import reference as reference_routes
from .routes import report as report_routes
from .routes import replay as replay_routes
from .routes import volume as volume_routes


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = PACKAGE_ROOT / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

NAV = [
    {"href": "/report", "label": "Report"},
    {"href": "/replay", "label": "Replay"},
    {"href": "/calibrate", "label": "Calibrate"},
    {"href": "/pilot", "label": "Pilot"},
    {"href": "/decision", "label": "Decision"},
    {"href": "/marking", "label": "Marking"},
    {"href": "/markout", "label": "Markouts"},
    {"href": "/pmm", "label": "PMM"},
    {"href": "/pmm-margin", "label": "PMM Margin"},
    {"href": "/reference", "label": "Reference"},
    {"href": "/opportunity", "label": "Opportunity"},
    {"href": "/market-quality", "label": "Market Quality"},
    {"href": "/volume", "label": "Volume"},
]


def create_app() -> FastAPI:
    app = FastAPI(title="Sanzan Replay")
    app.state.templates = templates
    app.state.nav = NAV

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request, "home.html", {"nav": NAV, "active": "/"}
        )

    app.include_router(replay_routes.router, prefix="/replay", tags=["replay"])
    app.include_router(calibrate_routes.router, prefix="/calibrate", tags=["calibrate"])
    app.include_router(pilot_routes.router, prefix="/pilot", tags=["pilot"])
    app.include_router(decision_routes.router, prefix="/decision", tags=["decision"])
    app.include_router(marking_routes.router, prefix="/marking", tags=["marking"])
    app.include_router(markout_routes.router, prefix="/markout", tags=["markout"])
    app.include_router(pmm_routes.router, prefix="/pmm", tags=["pmm"])
    app.include_router(pmm_margin_routes.router, prefix="/pmm-margin", tags=["pmm-margin"])
    app.include_router(reference_routes.router, prefix="/reference", tags=["reference"])
    app.include_router(report_routes.router, prefix="/report", tags=["report"])
    app.include_router(opportunity_routes.router, prefix="/opportunity", tags=["opportunity"])
    app.include_router(market_quality_routes.router, prefix="/market-quality", tags=["market-quality"])
    app.include_router(volume_routes.router, prefix="/volume", tags=["volume"])

    return app


app = create_app()
