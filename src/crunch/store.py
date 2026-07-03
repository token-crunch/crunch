"""SQLite results store."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

from crunch.errors import DuplicateRunError, WaveStateError
from crunch.models import ContextStrategy, FailureDetail, RunKey, RunRecord, RunStatus, WaveStatus

_SCHEMA_DDL = """
CREATE TABLE waves (
    wave_id     TEXT PRIMARY KEY,
    status      TEXT NOT NULL CHECK (status IN ('draft','frozen','retired','disclosed')),
    created_at  TEXT NOT NULL,
    frozen_at   TEXT,
    retired_at  TEXT,
    disclosed_at TEXT,
    freeze_hash TEXT
);

CREATE TABLE tasks (
    wave_id       TEXT NOT NULL REFERENCES waves(wave_id),
    task_id       TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    flagged       INTEGER NOT NULL DEFAULT 0,
    flag_reason   TEXT,
    PRIMARY KEY (wave_id, task_id)
);

CREATE TABLE runs (
    run_id           TEXT PRIMARY KEY,
    wave_id          TEXT NOT NULL,
    task_id          TEXT NOT NULL,
    agent            TEXT NOT NULL,
    model            TEXT NOT NULL,
    context_strategy TEXT NOT NULL CHECK (context_strategy IN ('none','agents_md','skills','okf')),
    run_index        INTEGER NOT NULL,
    attempt          INTEGER NOT NULL DEFAULT 1,
    harness_version  TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('passed','failed','infra_error',
                       'needs_review')),
    failure_detail   TEXT CHECK (failure_detail IN ('verifier_failed','timeout','turn_limit',
                       'budget_exceeded','agent_crash','container_error','api_error',
                       'verifier_error','verifier_flake') OR failure_detail IS NULL),
    score            REAL CHECK (score IS NULL OR (score >= 0.0 AND score <= 1.0)),
    input_tokens     INTEGER,
    output_tokens    INTEGER,
    cache_read_tokens  INTEGER,
    cache_write_tokens INTEGER,
    cost_usd         REAL,
    cost_source      TEXT CHECK (cost_source IN ('agent','pricing_table') OR cost_source IS NULL),
    wall_seconds     REAL,
    turns            INTEGER,
    run_dir          TEXT NOT NULL,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    FOREIGN KEY (wave_id, task_id) REFERENCES tasks(wave_id, task_id),
    UNIQUE (wave_id, task_id, agent, model, context_strategy, run_index, attempt, harness_version)
);

CREATE INDEX idx_runs_cell ON runs (wave_id, agent, model, context_strategy);
"""

_WAVE_ORDER: tuple[WaveStatus, ...] = (
    WaveStatus.DRAFT,
    WaveStatus.FROZEN,
    WaveStatus.RETIRED,
    WaveStatus.DISCLOSED,
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _in_clause(column: str, values: Sequence[object]) -> tuple[str, list[object]]:
    placeholders = ", ".join("?" for _ in values)
    return f"{column} IN ({placeholders})", list(values)


_COUNTED_RUNS_SQL = """
SELECT r.*
FROM runs r
JOIN tasks t ON r.wave_id = t.wave_id AND r.task_id = t.task_id
JOIN (
    SELECT wave_id, task_id, agent, model, context_strategy,
           run_index, harness_version, MAX(attempt) AS max_attempt
    FROM runs
    WHERE status NOT IN (?, ?)
    GROUP BY wave_id, task_id, agent, model, context_strategy,
             run_index, harness_version
) latest
  ON r.wave_id = latest.wave_id
 AND r.task_id = latest.task_id
 AND r.agent = latest.agent
 AND r.model = latest.model
 AND r.context_strategy = latest.context_strategy
 AND r.run_index = latest.run_index
 AND r.harness_version = latest.harness_version
 AND r.attempt = latest.max_attempt
WHERE """


def _row_to_run_record(row: sqlite3.Row) -> RunRecord:
    failure_raw = row["failure_detail"]
    return RunRecord(
        run_id=row["run_id"],
        wave_id=row["wave_id"],
        task_id=row["task_id"],
        agent=row["agent"],
        model=row["model"],
        context_strategy=ContextStrategy(row["context_strategy"]),
        run_index=row["run_index"],
        attempt=row["attempt"],
        harness_version=row["harness_version"],
        status=RunStatus(row["status"]),
        failure_detail=FailureDetail(failure_raw) if failure_raw is not None else None,
        score=row["score"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        cache_read_tokens=row["cache_read_tokens"],
        cache_write_tokens=row["cache_write_tokens"],
        cost_usd=row["cost_usd"],
        cost_source=row["cost_source"],
        wall_seconds=row["wall_seconds"],
        turns=row["turns"],
        run_dir=row["run_dir"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


class ResultsStore:
    """Append-only SQLite store for waves, tasks, and runs."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def init_schema(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self._conn.executescript(_SCHEMA_DDL)
            self._conn.execute("PRAGMA user_version=1")
            self._conn.commit()
        elif version != 1:
            raise WaveStateError(f"unsupported database schema version: {version}")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def insert_wave(self, wave_id: str) -> None:
        self._conn.execute(
            "INSERT INTO waves (wave_id, status, created_at) VALUES (?, ?, ?)",
            (wave_id, WaveStatus.DRAFT, _utc_now()),
        )
        self._conn.commit()

    def set_wave_status(
        self,
        wave_id: str,
        status: WaveStatus,
        *,
        freeze_hash: str | None = None,
    ) -> None:
        current = self.get_wave_status(wave_id)
        current_idx = _WAVE_ORDER.index(current)
        new_idx = _WAVE_ORDER.index(status)
        if new_idx != current_idx + 1:
            raise WaveStateError(f"invalid wave status transition: {current} -> {status}")

        now = _utc_now()
        if status == WaveStatus.FROZEN:
            self._conn.execute(
                "UPDATE waves SET status = ?, frozen_at = ?, freeze_hash = ? WHERE wave_id = ?",
                (status, now, freeze_hash, wave_id),
            )
        elif status == WaveStatus.RETIRED:
            self._conn.execute(
                "UPDATE waves SET status = ?, retired_at = ? WHERE wave_id = ?",
                (status, now, wave_id),
            )
        elif status == WaveStatus.DISCLOSED:
            self._conn.execute(
                "UPDATE waves SET status = ?, disclosed_at = ? WHERE wave_id = ?",
                (status, now, wave_id),
            )
        else:
            raise WaveStateError(f"invalid wave status transition: {current} -> {status}")

        self._conn.commit()

    def get_wave_status(self, wave_id: str) -> WaveStatus:
        row = self._conn.execute(
            "SELECT status FROM waves WHERE wave_id = ?",
            (wave_id,),
        ).fetchone()
        if row is None:
            raise WaveStateError(f"unknown wave: {wave_id}")
        return WaveStatus(row["status"])

    def upsert_task(self, wave_id: str, task_id: str, manifest_hash: str) -> None:
        self._conn.execute(
            """
            INSERT INTO tasks (wave_id, task_id, manifest_hash)
            VALUES (?, ?, ?)
            ON CONFLICT (wave_id, task_id) DO UPDATE SET manifest_hash = excluded.manifest_hash
            """,
            (wave_id, task_id, manifest_hash),
        )
        self._conn.commit()

    def flag_task(self, wave_id: str, task_id: str, reason: str) -> None:
        self._conn.execute(
            "UPDATE tasks SET flagged = 1, flag_reason = ? WHERE wave_id = ? AND task_id = ?",
            (reason, wave_id, task_id),
        )
        self._conn.commit()

    def task_exists(self, wave_id: str, task_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM tasks WHERE wave_id = ? AND task_id = ?",
            (wave_id, task_id),
        ).fetchone()
        return row is not None

    def flagged_tasks(self, wave_id: str) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT task_id, flag_reason FROM tasks WHERE wave_id = ? AND flagged = 1",
            (wave_id,),
        ).fetchall()
        return [(row["task_id"], row["flag_reason"] or "") for row in rows]

    def insert_run(self, record: RunRecord) -> None:
        try:
            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id, wave_id, task_id, agent, model, context_strategy,
                    run_index, attempt, harness_version, status, failure_detail,
                    score, input_tokens, output_tokens, cache_read_tokens,
                    cache_write_tokens, cost_usd, cost_source, wall_seconds,
                    turns, run_dir, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id,
                    record.wave_id,
                    record.task_id,
                    record.agent,
                    record.model,
                    record.context_strategy,
                    record.run_index,
                    record.attempt,
                    record.harness_version,
                    record.status,
                    record.failure_detail,
                    record.score,
                    record.input_tokens,
                    record.output_tokens,
                    record.cache_read_tokens,
                    record.cache_write_tokens,
                    record.cost_usd,
                    record.cost_source,
                    record.wall_seconds,
                    record.turns,
                    record.run_dir,
                    record.started_at,
                    record.finished_at,
                ),
            )
            self._conn.commit()
        except sqlite3.IntegrityError as exc:
            raise DuplicateRunError(
                f"duplicate run for {record.wave_id}/{record.task_id}/"
                f"{record.agent}/{record.model}/{record.context_strategy}/"
                f"r{record.run_index}a{record.attempt}"
            ) from exc

    def next_attempt(self, key: RunKey) -> int:
        row = self._conn.execute(
            """
            SELECT MAX(attempt) AS max_attempt
            FROM runs
            WHERE wave_id = ? AND task_id = ? AND agent = ? AND model = ?
              AND context_strategy = ? AND run_index = ? AND harness_version = ?
            """,
            (
                key.wave_id,
                key.task_id,
                key.agent,
                key.model,
                key.context_strategy,
                key.run_index,
                key.harness_version,
            ),
        ).fetchone()
        max_attempt = row["max_attempt"]
        return 1 if max_attempt is None else max_attempt + 1

    def has_valid_run(self, key: RunKey) -> bool:
        row = self._conn.execute(
            """
            SELECT 1
            FROM runs
            WHERE wave_id = ? AND task_id = ? AND agent = ? AND model = ?
              AND context_strategy = ? AND run_index = ? AND harness_version = ?
              AND status != ?
            LIMIT 1
            """,
            (
                key.wave_id,
                key.task_id,
                key.agent,
                key.model,
                key.context_strategy,
                key.run_index,
                key.harness_version,
                RunStatus.INFRA_ERROR,
            ),
        ).fetchone()
        return row is not None

    def query_runs(
        self,
        *,
        waves: Sequence[str] = (),
        agents: Sequence[str] = (),
        models: Sequence[str] = (),
        strategies: Sequence[ContextStrategy] = (),
    ) -> list[RunRecord]:
        clauses: list[str] = []
        params: list[object] = []

        if waves:
            clause, values = _in_clause("wave_id", waves)
            clauses.append(clause)
            params.extend(values)
        if agents:
            clause, values = _in_clause("agent", agents)
            clauses.append(clause)
            params.extend(values)
        if models:
            clause, values = _in_clause("model", models)
            clauses.append(clause)
            params.extend(values)
        if strategies:
            strategy_values = [str(s) for s in strategies]
            clause, values = _in_clause("context_strategy", strategy_values)
            clauses.append(clause)
            params.extend(values)

        sql = "SELECT * FROM runs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY started_at"
        rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_run_record(row) for row in rows]

    def counted_runs(
        self,
        *,
        waves: Sequence[str] = (),
        agents: Sequence[str] = (),
        models: Sequence[str] = (),
        strategies: Sequence[ContextStrategy] = (),
    ) -> list[RunRecord]:
        clauses: list[str] = [
            "r.status NOT IN (?, ?)",
            "t.flagged = 0",
        ]
        params: list[object] = [RunStatus.INFRA_ERROR, RunStatus.NEEDS_REVIEW]

        if waves:
            clause, values = _in_clause("r.wave_id", waves)
            clauses.append(clause)
            params.extend(values)
        if agents:
            clause, values = _in_clause("r.agent", agents)
            clauses.append(clause)
            params.extend(values)
        if models:
            clause, values = _in_clause("r.model", models)
            clauses.append(clause)
            params.extend(values)
        if strategies:
            strategy_values = [str(s) for s in strategies]
            clause, values = _in_clause("r.context_strategy", strategy_values)
            clauses.append(clause)
            params.extend(values)

        where = " AND ".join(clauses)
        sql = _COUNTED_RUNS_SQL + where + "\nORDER BY r.started_at"
        rows = self._conn.execute(
            sql,
            [RunStatus.INFRA_ERROR, RunStatus.NEEDS_REVIEW, *params],
        ).fetchall()
        return [_row_to_run_record(row) for row in rows]
