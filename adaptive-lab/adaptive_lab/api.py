"""FastAPI application server. Read-only over the experiment ledger; serves the React dashboard.

Run:  uvicorn adaptive_lab.api:app --port 8000      (env: AL_DB, AL_RUNS, AL_FRONTEND)
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .service import BadRequest, NotFound, Service

log = logging.getLogger("adaptive_lab.api")
ROOT = Path(__file__).resolve().parent.parent


def create_app(db=None, runs=None, frontend=None) -> FastAPI:
    svc = Service(db or os.environ.get("AL_DB", ROOT / "runs" / "ledger.sqlite"), runs or os.environ.get("AL_RUNS", ROOT / "runs"))
    app = FastAPI(title="Adaptive BTC Research Lab", version="1.0",
                  description="Simulation-only research server. No order routing or real-money execution exists in this code base.")
    app.state.svc = svc

    @app.exception_handler(NotFound)
    async def _nf(_: Request, e: NotFound):
        return JSONResponse(status_code=404, content={"error": str(e)})

    @app.exception_handler(BadRequest)
    async def _br(_: Request, e: BadRequest):
        return JSONResponse(status_code=400, content={"error": str(e)})

    @app.exception_handler(Exception)
    async def _err(_: Request, e: Exception):
        log.exception("unhandled error")
        return JSONResponse(status_code=500, content={"error": f"internal error: {type(e).__name__}"})

    @app.get("/api/health")
    def health():
        return {"ok": True, "simulation_only": True, "db": str(svc.db_path), "runs": len(svc.ledger.runs())}

    @app.get("/api/runs")
    def runs():
        return svc.runs()

    @app.get("/api/runs/{run_id}")
    def run(run_id: str):
        return svc.run(run_id)

    @app.get("/api/runs/{run_id}/metrics")
    def metrics(run_id: str, phase: Optional[str] = None):
        return svc.metrics(run_id, phase)

    @app.get("/api/runs/{run_id}/calibration")
    def calibration(run_id: str, model: str = "ensemble", phase: str = "holdout", bins: int = Query(10, ge=2, le=50)):
        return svc.calibration(run_id, model, phase, bins)

    @app.get("/api/runs/{run_id}/equity")
    def equity(run_id: str, model: str = "ensemble", phase: str = "holdout", threshold: float = 0.0, cost_bps: Optional[float] = None):
        return svc.equity(run_id, model, phase, threshold, cost_bps)

    @app.get("/api/runs/{run_id}/rolling")
    def rolling(run_id: str, model: str = "ensemble", phase: Optional[str] = None, window: int = 500):
        return svc.rolling(run_id, model, phase, window)

    @app.get("/api/runs/{run_id}/regimes")
    def regimes(run_id: str, model: str = "ensemble", phase: str = "holdout"):
        return svc.regimes(run_id, model, phase)

    @app.get("/api/runs/{run_id}/predictions")
    def predictions(run_id: str, model: Optional[str] = None, phase: Optional[str] = None, correct: Optional[bool] = None,
                    limit: int = Query(200, ge=1, le=5000), offset: int = Query(0, ge=0)):
        return svc.predictions(run_id, model, phase, correct, limit, offset)

    @app.get("/api/runs/{run_id}/drift")
    def drift(run_id: str):
        return svc.drift(run_id)

    @app.get("/api/live/status")
    def live():
        return svc.live()

    fe = Path(frontend or os.environ.get("AL_FRONTEND", ROOT / "frontend"))
    if fe.exists():
        app.mount("/", StaticFiles(directory=fe, html=True), name="frontend")
    return app


app = create_app() if os.environ.get("AL_NO_APP") != "1" else None
