"""Persistent record of runs, EVERY simulated prediction (right or wrong), drift events and metrics (SQLite)."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, created REAL, status TEXT, config TEXT, data_info TEXT, code_version TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS predictions (
  run_id TEXT, model TEXT, time TEXT, label_time TEXT, phase TEXT, fold INTEGER, regime TEXT,
  p_up REAL, y REAL, ret REAL, correct INTEGER, uncertainty REAL);
CREATE INDEX IF NOT EXISTS ix_pred ON predictions(run_id, model, phase, time);
CREATE TABLE IF NOT EXISTS drift_events (
  run_id TEXT, time TEXT, detector TEXT, model TEXT, stat REAL, detail TEXT);
CREATE TABLE IF NOT EXISTS metrics (run_id TEXT, model TEXT, phase TEXT, payload TEXT,
  PRIMARY KEY (run_id, model, phase));
CREATE TABLE IF NOT EXISTS live_state (key TEXT PRIMARY KEY, value TEXT, updated REAL);
"""


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # runs
    def start_run(self, run_id, config, data_info=None, code_version=""):
        with self.conn() as c:
            c.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?)",
                      (run_id, time.time(), "running", json.dumps(config, default=str), json.dumps(data_info or {}, default=str), code_version, None))

    def finish_run(self, run_id, status="done", error=None):
        with self.conn() as c:
            c.execute("UPDATE runs SET status=?, error=? WHERE run_id=?", (status, error, run_id))

    def runs(self):
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT run_id, created, status, config, data_info, error FROM runs ORDER BY created DESC")]

    def run(self, run_id):
        with self.conn() as c:
            r = c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            return dict(r) if r else None

    # predictions
    def add_predictions(self, rows):
        if not rows:
            return
        with self.conn() as c:
            c.executemany("INSERT INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                (r["run_id"], r["model"], str(r["time"]), str(r["label_time"]), r["phase"], int(r["fold"]), r.get("regime"),
                 float(r["p_up"]), None if r.get("y") is None else float(r["y"]), None if r.get("ret") is None else float(r["ret"]),
                 None if r.get("y") is None else int((r["p_up"] >= 0.5) == (r["y"] == 1)), r.get("uncertainty")) for r in rows])

    def resolve_predictions(self, run_id, outcomes):
        """Fill in outcomes [(time, y, ret), ...] of paper predictions once their label time has passed."""
        if not outcomes:
            return
        with self.conn() as c:
            c.executemany("UPDATE predictions SET y=?, ret=?, correct=CASE WHEN (p_up >= 0.5) = (? = 1) THEN 1 ELSE 0 END "
                          "WHERE run_id=? AND time=? AND y IS NULL",
                          [(float(y), float(r), int(y), run_id, str(t)) for t, y, r in outcomes])

    def predictions(self, run_id, model=None, phase=None, correct=None, limit=200, offset=0):
        q, a = "SELECT * FROM predictions WHERE run_id=?", [run_id]
        if model:
            q += " AND model=?"; a.append(model)
        if phase:
            q += " AND phase=?"; a.append(phase)
        if correct is not None:
            q += " AND correct=?"; a.append(int(correct))
        q += " ORDER BY time DESC LIMIT ? OFFSET ?"; a += [int(limit), int(offset)]
        with self.conn() as c:
            return [dict(r) for r in c.execute(q, a)]

    def count_predictions(self, run_id):
        with self.conn() as c:
            return {r[0]: r[1] for r in c.execute("SELECT model, COUNT(*) FROM predictions WHERE run_id=? GROUP BY model", (run_id,))}

    def prediction_frame(self, run_id, model=None, phase=None):
        import pandas as pd
        q, a = "SELECT * FROM predictions WHERE run_id=?", [run_id]
        if model:
            q += " AND model=?"; a.append(model)
        if phase:
            q += " AND phase=?"; a.append(phase)
        with self.conn() as c:
            return pd.read_sql_query(q + " ORDER BY time", c, params=a)

    # drift and metrics
    def add_drift(self, run_id, events):
        if not events:
            return
        with self.conn() as c:
            c.executemany("INSERT INTO drift_events VALUES (?,?,?,?,?,?)",
                          [(run_id, str(e["time"]), e["detector"], e.get("model"), float(e.get("stat", 0) or 0), json.dumps(e.get("detail", {}), default=str)) for e in events])

    def drift(self, run_id, limit=500):
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM drift_events WHERE run_id=? ORDER BY time LIMIT ?", (run_id, limit))]

    def put_metrics(self, run_id, model, phase, payload):
        with self.conn() as c:
            c.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?)", (run_id, model, phase, json.dumps(payload, default=float)))

    def metrics(self, run_id):
        with self.conn() as c:
            return [dict(model=r["model"], phase=r["phase"], **json.loads(r["payload"])) for r in c.execute("SELECT * FROM metrics WHERE run_id=?", (run_id,))]

    def set_live(self, key, value):
        with self.conn() as c:
            c.execute("INSERT OR REPLACE INTO live_state VALUES (?,?,?)", (key, json.dumps(value, default=str), time.time()))

    def live(self):
        with self.conn() as c:
            return {r["key"]: dict(value=json.loads(r["value"]), updated=r["updated"]) for r in c.execute("SELECT * FROM live_state")}
