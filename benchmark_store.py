import csv
import io
import os
import sqlite3
import uuid
from datetime import datetime, timezone

DB_PATH = os.getenv("BENCHMARK_DB", "/data/benchmarks.db")


def now():
    return datetime.now(timezone.utc).timestamp()


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE IF NOT EXISTS benchmark_runs (
            run_id TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            scenario TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'running',
            failure_at REAL NOT NULL,
            detected_at REAL,
            remediation_started_at REAL,
            recovered_at REAL,
            incident_id TEXT,
            created_at REAL NOT NULL
        )
    """)
    db.commit()
    return db


def create_run(mode, scenario, resource_id):
    if mode not in ("manual", "automated"):
        raise ValueError("mode must be manual or automated")
    if scenario not in ("HighCPU", "HealthCheckFailed"):
        raise ValueError("Unsupported benchmark scenario")

    timestamp = now()
    run_id = "bench-" + uuid.uuid4().hex[:10]

    with connect() as db:
        db.execute("""
            INSERT INTO benchmark_runs
            (run_id, mode, scenario, resource_id, failure_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (run_id, mode, scenario, resource_id, timestamp, timestamp))

    return run_id


def get_run(run_id):
    with connect() as db:
        row = db.execute(
            "SELECT * FROM benchmark_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    return dict(row) if row else None


def get_runs():
    with connect() as db:
        rows = db.execute(
            "SELECT * FROM benchmark_runs ORDER BY created_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def record_detection(resource_id, scenario, incident_id):
    with connect() as db:
        row = db.execute("""
            SELECT run_id FROM benchmark_runs
            WHERE mode = 'automated'
              AND outcome = 'running'
              AND resource_id = ?
              AND scenario = ?
              AND detected_at IS NULL
            ORDER BY created_at DESC LIMIT 1
        """, (resource_id, scenario)).fetchone()

        if row:
            db.execute("""
                UPDATE benchmark_runs
                SET detected_at = ?, incident_id = ?
                WHERE run_id = ?
            """, (now(), incident_id, row["run_id"]))


def record_remediation_start(incident_id):
    with connect() as db:
        db.execute("""
            UPDATE benchmark_runs
            SET remediation_started_at = COALESCE(remediation_started_at, ?)
            WHERE incident_id = ? AND mode = 'automated'
              AND outcome = 'running'
        """, (now(), incident_id))


def finish_incident(incident_id, outcome):
    if outcome not in ("success", "failed", "escalated"):
        raise ValueError("Invalid benchmark outcome")

    with connect() as db:
        db.execute("""
            UPDATE benchmark_runs
            SET outcome = ?, recovered_at = ?
            WHERE incident_id = ? AND mode = 'automated'
              AND outcome = 'running'
        """, (outcome, now(), incident_id))


def manual_event(run_id, event):
    columns = {
        "detected": "detected_at",
        "recovery-start": "remediation_started_at",
    }
    column = columns.get(event)
    if not column:
        raise ValueError("Invalid manual event")

    with connect() as db:
        cursor = db.execute(
            f"UPDATE benchmark_runs SET {column} = ? "
            "WHERE run_id = ? AND mode = 'manual' AND outcome = 'running'",
            (now(), run_id),
        )
        if cursor.rowcount == 0:
            raise ValueError("Manual benchmark run not found or already completed")


def finish_manual(run_id, outcome):
    if outcome not in ("success", "failed"):
        raise ValueError("Manual outcome must be success or failed")

    with connect() as db:
        cursor = db.execute("""
            UPDATE benchmark_runs SET outcome = ?, recovered_at = ?
            WHERE run_id = ? AND mode = 'manual' AND outcome = 'running'
        """, (outcome, now(), run_id))
        if cursor.rowcount == 0:
            raise ValueError("Manual benchmark run not found or already completed")


def manual_active(resource_id):
    with connect() as db:
        row = db.execute("""
            SELECT 1 FROM benchmark_runs
            WHERE mode = 'manual' AND resource_id = ?
              AND outcome = 'running'
            LIMIT 1
        """, (resource_id,)).fetchone()
    return row is not None


def prometheus_metrics():
    runs = get_runs()
    groups = {}

    for run in runs:
        key = (run["mode"], run["scenario"], run["outcome"])
        groups.setdefault(key, []).append(run)

    lines = [
        "# HELP self_healing_benchmark_runs_total Benchmark runs by outcome.",
        "# TYPE self_healing_benchmark_runs_total gauge",
        "# HELP self_healing_benchmark_avg_detection_seconds Average detection time.",
        "# TYPE self_healing_benchmark_avg_detection_seconds gauge",
        "# HELP self_healing_benchmark_avg_recovery_seconds Average recovery execution time.",
        "# TYPE self_healing_benchmark_avg_recovery_seconds gauge",
        "# HELP self_healing_benchmark_avg_mttr_seconds Average total recovery time for successful runs.",
        "# TYPE self_healing_benchmark_avg_mttr_seconds gauge",
        "# HELP self_healing_benchmark_success_rate Successful runs divided by completed runs.",
        "# TYPE self_healing_benchmark_success_rate gauge",
    ]

    def label(value):
        return str(value).replace("\\", "\\\\").replace('"', '\\"')

    for (mode, scenario, outcome), items in groups.items():
        labels = f'mode="{label(mode)}",scenario="{label(scenario)}",outcome="{label(outcome)}"'
        lines.append(f"self_healing_benchmark_runs_total{{{labels}}} {len(items)}")

    for mode in ("manual", "automated"):
        for scenario in ("HighCPU", "HealthCheckFailed"):
            selected = [
                run for run in runs
                if run["mode"] == mode and run["scenario"] == scenario
            ]
            base = f'mode="{mode}",scenario="{scenario}"'

            detected = [
                r["detected_at"] - r["failure_at"]
                for r in selected if r["detected_at"] is not None
            ]
            recovered = [
                r["recovered_at"] - r["remediation_started_at"]
                for r in selected
                if r["recovered_at"] is not None
                and r["remediation_started_at"] is not None
            ]
            successful_mttr = [
                r["recovered_at"] - r["failure_at"]
                for r in selected
                if r["outcome"] == "success" and r["recovered_at"] is not None
            ]

            completed = [r for r in selected if r["outcome"] in ("success", "failed", "escalated")]
            successes = [r for r in selected if r["outcome"] == "success"]

            for metric, values in (
                ("self_healing_benchmark_avg_detection_seconds", detected),
                ("self_healing_benchmark_avg_recovery_seconds", recovered),
                ("self_healing_benchmark_avg_mttr_seconds", successful_mttr),
            ):
                if values:
                    lines.append(f"{metric}{{{base}}} {sum(values) / len(values):.3f}")

            if completed:
                lines.append(
                    f"self_healing_benchmark_success_rate{{{base}}} "
                    f"{len(successes) / len(completed):.4f}"
                )

    return "\n".join(lines) + "\n"


def export_csv():
    rows = get_runs()
    output = io.StringIO()
    fields = [
        "run_id", "mode", "scenario", "resource_id", "outcome",
        "failure_at", "detected_at", "remediation_started_at",
        "recovered_at", "incident_id",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()

    for run in rows:
        row = {field: run.get(field) for field in fields}
        for field in ("failure_at", "detected_at", "remediation_started_at", "recovered_at"):
            value = row[field]
            row[field] = (
                datetime.fromtimestamp(value, timezone.utc).isoformat()
                if value is not None else ""
            )
        writer.writerow(row)

    return output.getvalue()
