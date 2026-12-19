"""Bound raw API history while retaining cumulative costs and task ceilings across restarts."""
from contextlib import closing
import json
import sqlite3
import time
from uuid import uuid4

from llm_gateway import estimate_cost_cny
from secret_redaction import redact_text


COLUMNS = ("requests","failed","cancelled","missing","inputs","outputs","cost")
ZERO = (0, 0, 0, 0, 0, 0, 0.0)


def _entries(path):
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("status") not in ("failed","cancelled","response_received"):
                continue
            task, project = row.get("task") or "", row.get("project") or ""
            if not isinstance(task,str) or not isinstance(project,str):
                continue
            inputs, outputs = row.get("input",0), row.get("output",0)
            inputs = inputs if type(inputs) is int and inputs >= 0 else 0
            outputs = outputs if type(outputs) is int and outputs >= 0 else 0
            stored = row.get("cost_cny")
            if type(stored) not in (int,float) or not 0 <= stored < float("inf"):
                # A later rate-table update must not retroactively bill a receipt
                # explicitly marked unpriced. Preserve known cache hits on recovery.
                stored = 0.0 if row.get("pricing_unknown") else estimate_cost_cny(str(row.get("model") or ""), {
                    "prompt_tokens":inputs, "completion_tokens":outputs,
                    "prompt_cache_hit_tokens": row.get("cached_input", 0)})
            yield redact_text(task), redact_text(project), (1, int(row["status"]=="failed"), int(row["status"]=="cancelled"),
                                  int(not row.get("usage_known")), inputs, outputs, stored)


def _add(a,b):
    return tuple(x+y for x,y in zip(a,b))


def _segment(path):
    return path.with_name(f"{path.name}.{time.time_ns()}.{uuid4().hex}.pending")


def defer_usage(path, payload):
    """When a long rotation owns the lock, publish this row as its own immutable segment."""
    pending = _segment(path)
    staging = pending.with_suffix(".part")
    staging.write_bytes(payload)
    staging.replace(pending)


def settle_usage(path, *, rotate=False):
    """Called under the file lock. A committed pending segment is safe to replay after a crash."""
    if rotate:
        path.replace(_segment(path))
    segments = sorted(path.parent.glob(path.name+".*.pending"))
    for pending in segments:
        with closing(sqlite3.connect(str(path)+".totals.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS archived (name TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS totals (task TEXT, project TEXT, requests INTEGER,
                        failed INTEGER, cancelled INTEGER, missing INTEGER, inputs INTEGER, outputs INTEGER,
                        cost REAL, PRIMARY KEY(task,project))""")
            if not db.execute("SELECT 1 FROM archived WHERE name=?",(pending.name,)).fetchone():
                groups = {}
                for task, project, stats in _entries(pending):
                    key = task, project
                    groups[key] = _add(groups.get(key,ZERO),stats)
                db.executemany("INSERT INTO totals VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(task,project) DO UPDATE SET " +
                               ", ".join(f"{c}=totals.{c}+excluded.{c}" for c in COLUMNS),
                               ((*key,*stats) for key,stats in groups.items()))
                db.execute("INSERT INTO archived VALUES (?)",(pending.name,))
        try:
            pending.replace(pending.with_suffix(".archive"))
        except PermissionError:
            # A Windows viewer may hold the file without FILE_SHARE_DELETE.
            # The per-segment receipt already protects its totals on the next pass.
            continue
        for old in sorted(path.parent.glob(path.name+".*.archive"),reverse=True)[2:]:
            try:
                old.unlink()
            except PermissionError:
                continue
    if segments:
        # A receipt protects only a still-pending file. The rename is already durable when
        # it disappears from this directory, so totals survive without an ever-growing receipt list.
        live = {p.name for p in path.parent.glob(path.name+".*.pending")}
        with closing(sqlite3.connect(str(path)+".totals.sqlite3")) as db, db:
            stale = [(name,) for name, in db.execute("SELECT name FROM archived") if name not in live]
            db.executemany("DELETE FROM archived WHERE name=?", stale)


def usage_totals(path, *, task=None, project=None):
    settle_usage(path)
    result = ZERO
    database = path.with_name(path.name+".totals.sqlite3")
    if database.is_file():
        query = "SELECT "+",".join(f"coalesce(sum({c}),0)" for c in COLUMNS)+" FROM totals"
        conditions, parameters = [], []
        for key, value in (("task",task),("project",project)):
            if value is not None:
                conditions.append(key+"=?")
                parameters.append(value)
        if conditions:
            query += " WHERE "+" AND ".join(conditions)
        with closing(sqlite3.connect(database)) as db:
            result = db.execute(query,parameters).fetchone()
    for row_task, row_project, stats in _entries(path):
        if (task is None or row_task==task) and (project is None or row_project==project):
            result = _add(result,stats)
    return result
