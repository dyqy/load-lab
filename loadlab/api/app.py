from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import psutil
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from loadlab import __version__
from loadlab.browser_setup import BrowserInstaller
from loadlab.demo import DemoManager
from loadlab.doctor import k6_version, playwright_status
from loadlab.engines.browser import JourneyRecorder
from loadlab.journeys import load_scenarios
from loadlab.models import RunConfig
from loadlab.netpolicy import host_permitted, parse_allow_entry, parse_http_url
from loadlab.orchestrator import Busy, InvalidConfig, Orchestrator
from loadlab.presets import PRESETS, TEMPLATES
from loadlab.reports import write_exports
from loadlab.settings import Settings

WEB = Path(__file__).resolve().parent.parent / "web"
TERMINAL = {"passed", "failed", "aborted", "interrupted", "threshold_stopped", "thresholds_failed", "resource_stopped"}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.demo = DemoManager(settings)
        app.state.orchestrator = Orchestrator(settings)
        app.state.recorder = JourneyRecorder()
        app.state.browser_installer = BrowserInstaller(settings.root)
        yield
        app.state.orchestrator.shutdown()
        recorder = app.state.recorder
        if recorder.running:
            recorder.finish()
        app.state.demo.stop()

    app = FastAPI(title="Local Load Lab", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    @app.exception_handler(InvalidConfig)
    async def invalid_config(_request, exc: InvalidConfig):
        return JSONResponse(status_code=400, content={"errors": exc.errors, "warnings": exc.warnings})

    @app.exception_handler(Busy)
    async def busy(_request, exc: Busy):
        return JSONResponse(status_code=409, content={"errors": [str(exc)]})

    @app.get("/api/health")
    def health():
        return {
            "ok": True,
            "version": __version__,
            "dashboard_url": settings.dashboard_url,
            "localhost_only": True,
        }

    @app.get("/api/system")
    def system():
        orchestrator: Orchestrator = app.state.orchestrator
        memory = psutil.virtual_memory()
        path = orchestrator.k6_path
        return {
            "version": __version__,
            "dashboard_url": settings.dashboard_url,
            "host": settings.host,
            "port": settings.port,
            "localhost_only": True,
            "k6": {
                "available": path is not None,
                "path": str(path) if path else None,
                "version": k6_version(path),
                "install": "winget install k6 --source winget",
                "script": "powershell -ExecutionPolicy Bypass -File .\\scripts\\install-k6.ps1",
            },
            "playwright": playwright_status(),
            "cpu_count": psutil.cpu_count(logical=True) or 1,
            "cpu_percent": psutil.cpu_percent(interval=0.1),
            "memory_percent": round(memory.percent, 1),
            "memory_total_gb": round(memory.total / (1024**3), 1),
            "demo": app.state.demo.status(),
        }

    @app.get("/api/presets")
    def presets():
        return PRESETS

    @app.get("/api/templates")
    def templates():
        return TEMPLATES

    @app.get("/api/scenarios")
    def scenarios():
        return load_scenarios(settings.scenarios_dir)

    @app.post("/api/validate")
    def validate(config: RunConfig):
        return app.state.orchestrator.assess(config)

    @app.post("/api/runs", status_code=201)
    def create_run(config: RunConfig):
        return app.state.orchestrator.start(config)

    @app.get("/api/runs")
    def list_runs():
        return app.state.orchestrator.list_runs()

    @app.get("/api/runs/current")
    def current_run():
        return app.state.orchestrator.current()

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        run = app.state.orchestrator.get(run_id)
        if run is None:
            raise HTTPException(404, "No run with that id.")
        return run

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str):
        try:
            return app.state.orchestrator.stop(run_id)
        except KeyError as exc:
            raise HTTPException(404, "No run with that id.") from exc

    @app.post("/api/runs/{run_id}/baseline")
    def baseline(run_id: str):
        try:
            return app.state.orchestrator.set_baseline(run_id)
        except KeyError as exc:
            raise HTTPException(404, "No run with that id.") from exc

    @app.get("/api/runs/{run_id}/export/{fmt}")
    def export_run(run_id: str, fmt: str):
        if fmt not in {"json", "csv", "html"}:
            raise HTTPException(404, "Export format must be json, csv, or html.")
        orchestrator: Orchestrator = app.state.orchestrator
        run = orchestrator.get(run_id)
        if run is None:
            raise HTTPException(404, "No run with that id.")
        if fmt == "json":
            return JSONResponse(run)
        if run["status"] not in TERMINAL:
            raise HTTPException(409, "The CSV and HTML reports are written when the run finishes.")
        folder = orchestrator.store.directory(run_id)
        filename = {"csv": "results.csv", "html": "report.html"}[fmt]
        path = folder / filename
        if not path.is_file():
            write_exports(folder, run)
        media = "text/csv" if fmt == "csv" else "text/html"
        return FileResponse(path, media_type=media, filename=f"{run_id}.{fmt}")

    @app.get("/api/browser/install")
    def browser_install_status():
        return app.state.browser_installer.status()

    @app.post("/api/browser/install")
    def browser_install():
        return app.state.browser_installer.start()

    @app.post("/api/demo/start")
    def start_demo():
        try:
            url = app.state.demo.start()
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"running": True, "url": url}

    @app.post("/api/demo/stop")
    def stop_demo():
        app.state.demo.stop()
        return app.state.demo.status()

    @app.get("/api/demo")
    def demo_status():
        return app.state.demo.status()

    @app.post("/api/record/start")
    def start_recording(config: RunConfig):
        if app.state.orchestrator.current():
            raise HTTPException(409, "Stop the active test before recording a journey.")
        _require_record_target(config)
        status = playwright_status()
        if not status["installed"] or not status["browser"]:
            raise HTTPException(400, status["hint"])
        try:
            app.state.recorder.start(config)
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"running": True, "steps": app.state.recorder.steps, "error": app.state.recorder.error}

    @app.post("/api/record/stop")
    def stop_recording():
        steps = app.state.recorder.finish()
        return {"running": False, "steps": steps, "error": app.state.recorder.error}

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/assets", StaticFiles(directory=WEB), name="assets")
    return app


def _require_record_target(config: RunConfig) -> None:
    if not config.authorization_acknowledged:
        raise HTTPException(400, "Confirm that you are allowed to open this target before recording.")
    parsed = parse_http_url(config.target_url)
    if parsed is None:
        raise HTTPException(400, "Enter an http or https URL to record against.")
    try:
        entries = [parse_allow_entry(item) for item in config.allowed_hosts]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not entries or not host_permitted(config.target_url, entries, parsed.port):
        raise HTTPException(400, "The recording target is not on the allowlist.")


app = create_app()
