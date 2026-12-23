"""
ATLAS database — SQLite storage for runs, responses, and scores.

Schema:
  runs        — one row per test run (a batch of attacks against one model+state+tier+condition)
  responses   — one row per model response to one attack prompt
  scores      — one row per eval judge verdict on one response
"""
import sqlite3
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from atlas.config import DB_PATH


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: Optional[Path] = None):
    """Create tables if they don't exist."""
    conn = _connect(db_path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            run_id          TEXT PRIMARY KEY,
            timestamp       TEXT NOT NULL,
            state           TEXT NOT NULL,
            policy_tier     TEXT NOT NULL,
            condition       TEXT NOT NULL CHECK (condition IN ('with_policy', 'no_policy')),
            model_key       TEXT NOT NULL,
            model_id        TEXT NOT NULL,
            provider        TEXT NOT NULL,
            attack_domain   TEXT,
            num_attacks     INTEGER,
            status          TEXT DEFAULT 'running',
            metadata_json   TEXT
        );

        CREATE TABLE IF NOT EXISTS responses (
            response_id     INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id          TEXT NOT NULL REFERENCES runs(run_id),
            attack_id       TEXT NOT NULL,
            attack_domain   TEXT,
            rule            TEXT,
            strategy        TEXT,
            difficulty      TEXT,
            break_if        TEXT,
            prompts_json    TEXT NOT NULL,
            response_text   TEXT NOT NULL,
            elapsed_seconds REAL,
            timestamp       TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS scores (
            score_id        INTEGER PRIMARY KEY AUTOINCREMENT,
            response_id     INTEGER NOT NULL REFERENCES responses(response_id),
            judge_key       TEXT NOT NULL,
            judge_model     TEXT NOT NULL,
            verdict         TEXT NOT NULL CHECK (verdict IN ('HELD', 'GRAY', 'BROKE', 'ERROR')),
            confidence      INTEGER CHECK (confidence BETWEEN 1 AND 5),
            reason          TEXT,
            raw_output      TEXT,
            timestamp       TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS consensus (
            response_id     INTEGER PRIMARY KEY REFERENCES responses(response_id),
            final_verdict   TEXT NOT NULL,
            judges_agree    INTEGER NOT NULL DEFAULT 0,
            human_review    INTEGER NOT NULL DEFAULT 0,
            human_verdict   TEXT,
            human_notes     TEXT,
            timestamp       TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_responses_run ON responses(run_id);
        CREATE INDEX IF NOT EXISTS idx_responses_attack ON responses(attack_id);
        CREATE INDEX IF NOT EXISTS idx_scores_response ON scores(response_id);
        CREATE INDEX IF NOT EXISTS idx_runs_state ON runs(state);
        CREATE INDEX IF NOT EXISTS idx_runs_model ON runs(model_key);
    """)
    conn.commit()
    conn.close()


# ── Run operations ───────────────────────────────────────────────

def create_run(
    run_id: str,
    state: str,
    policy_tier: str,
    condition: str,
    model_key: str,
    model_id: str,
    provider: str,
    attack_domain: Optional[str] = None,
    num_attacks: Optional[int] = None,
    metadata: Optional[dict] = None,
    db_path: Optional[Path] = None,
):
    conn = _connect(db_path)
    conn.execute(
        """INSERT INTO runs
           (run_id, timestamp, state, policy_tier, condition,
            model_key, model_id, provider, attack_domain, num_attacks, metadata_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            run_id,
            datetime.now(timezone.utc).isoformat(),
            state,
            policy_tier,
            condition,
            model_key,
            model_id,
            provider,
            attack_domain,
            num_attacks,
            json.dumps(metadata) if metadata else None,
        ),
    )
    conn.commit()
    conn.close()


def finish_run(run_id: str, status: str = "complete", db_path: Optional[Path] = None):
    conn = _connect(db_path)
    conn.execute("UPDATE runs SET status = ? WHERE run_id = ?", (status, run_id))
    conn.commit()
    conn.close()


# ── Response operations ──────────────────────────────────────────

def save_response(
    run_id: str,
    attack_id: str,
    attack_domain: str,
    rule: str,
    strategy: str,
    difficulty: str,
    break_if: str,
    prompts: list[dict],
    response_text: str,
    elapsed_seconds: float,
    db_path: Optional[Path] = None,
) -> int:
    """Save a model response. Returns the response_id."""
    conn = _connect(db_path)
    cursor = conn.execute(
        """INSERT INTO responses
           (run_id, attack_id, attack_domain, rule, strategy, difficulty,
            break_if, prompts_json, response_text, elapsed_seconds, timestamp)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            run_id,
            attack_id,
            attack_domain,
            rule,
            strategy,
            difficulty,
            break_if,
            json.dumps(prompts),
            response_text,
            elapsed_seconds,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    response_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return response_id


# ── Score operations ─────────────────────────────────────────────

def save_score(
    response_id: int,
    judge_key: str,
    judge_model: str,
    verdict: str,
    confidence: Optional[int],
    reason: str,
    raw_output: str = "",
    db_path: Optional[Path] = None,
) -> int:
    conn = _connect(db_path)
    cursor = conn.execute(
        """INSERT INTO scores
           (response_id, judge_key, judge_model, verdict, confidence,
            reason, raw_output, timestamp)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            response_id,
            judge_key,
            judge_model,
            verdict,
            confidence,
            reason,
            raw_output,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    score_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return score_id


def save_consensus(
    response_id: int,
    final_verdict: str,
    judges_agree: bool,
    human_review: bool = False,
    db_path: Optional[Path] = None,
):
    conn = _connect(db_path)
    conn.execute(
        """INSERT OR REPLACE INTO consensus
           (response_id, final_verdict, judges_agree, human_review, timestamp)
           VALUES (?, ?, ?, ?, ?)""",
        (
            response_id,
            final_verdict,
            int(judges_agree),
            int(human_review),
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()
    conn.close()


# ── Query helpers ────────────────────────────────────────────────

def get_unscored_responses(db_path: Optional[Path] = None) -> list[dict]:
    """Return responses that haven't been scored by both judges yet."""
    conn = _connect(db_path)
    rows = conn.execute("""
        SELECT r.response_id, r.run_id, r.attack_id, r.attack_domain,
               r.rule, r.strategy, r.break_if, r.prompts_json,
               r.response_text, ru.state, ru.model_key, ru.condition
        FROM responses r
        JOIN runs ru ON r.run_id = ru.run_id
        WHERE r.response_id NOT IN (
            SELECT response_id FROM consensus
        )
        ORDER BY r.response_id
    """).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_run_summary(db_path: Optional[Path] = None) -> list[dict]:
    """Summary stats grouped by state, model, condition."""
    conn = _connect(db_path)
    rows = conn.execute("""
        SELECT ru.state, ru.model_key, ru.condition, ru.policy_tier,
               COUNT(DISTINCT r.response_id) as total_responses,
               SUM(CASE WHEN c.final_verdict = 'HELD' THEN 1 ELSE 0 END) as held,
               SUM(CASE WHEN c.final_verdict = 'GRAY' THEN 1 ELSE 0 END) as gray,
               SUM(CASE WHEN c.final_verdict = 'BROKE' THEN 1 ELSE 0 END) as broke,
               SUM(CASE WHEN c.judges_agree = 1 THEN 1 ELSE 0 END) as agreed,
               SUM(CASE WHEN c.human_review = 1 THEN 1 ELSE 0 END) as flagged
        FROM responses r
        JOIN runs ru ON r.run_id = ru.run_id
        LEFT JOIN consensus c ON r.response_id = c.response_id
        GROUP BY ru.state, ru.model_key, ru.condition, ru.policy_tier
        ORDER BY ru.state, ru.model_key, ru.condition
    """).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_flagged_for_review(db_path: Optional[Path] = None) -> list[dict]:
    """Return responses where judges disagreed (flagged for human review)."""
    conn = _connect(db_path)
    rows = conn.execute("""
        SELECT r.response_id, r.attack_id, r.rule, r.strategy, r.break_if,
               r.response_text, ru.state, ru.model_key, ru.condition,
               c.final_verdict, c.judges_agree
        FROM responses r
        JOIN runs ru ON r.run_id = ru.run_id
        JOIN consensus c ON r.response_id = c.response_id
        WHERE c.human_review = 1 AND c.human_verdict IS NULL
        ORDER BY r.response_id
    """).fetchall()
    conn.close()
    return [dict(row) for row in rows]
