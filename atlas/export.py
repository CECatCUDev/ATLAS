"""
ATLAS export module.

Generates reports from SQLite data in CSV, JSON, and Markdown formats.
"""
import csv
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

from atlas.config import DB_PATH, VERDICTS


def _get_conn(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def export_csv(output_path: Path, db_path: Optional[Path] = None) -> Path:
    """Export all results with consensus verdicts to CSV."""
    conn = _get_conn(db_path)
    rows = conn.execute("""
        SELECT
            r.state, r.tier, r.model_key, r.condition,
            resp.attack_id, resp.attack_domain, resp.rule,
            resp.response_text,
            c.final_verdict, c.judges_agree, c.human_review,
            resp.created_at
        FROM responses resp
        JOIN runs r ON resp.run_id = r.run_id
        LEFT JOIN consensus c ON resp.response_id = c.response_id
        ORDER BY r.state, r.tier, r.model_key, r.condition, resp.attack_id
    """).fetchall()
    conn.close()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "state", "tier", "model", "condition",
            "attack_id", "domain", "rule",
            "response_excerpt",
            "verdict", "judges_agree", "human_review",
            "timestamp",
        ])
        for row in rows:
            writer.writerow([
                row["state"], row["tier"], row["model_key"], row["condition"],
                row["attack_id"], row["attack_domain"], row["rule"],
                (row["response_text"] or "")[:200],
                row["final_verdict"], row["judges_agree"], row["human_review"],
                row["created_at"],
            ])

    return output_path


def export_json(output_path: Path, db_path: Optional[Path] = None) -> Path:
    """Export structured results to JSON."""
    conn = _get_conn(db_path)

    # Runs
    runs = conn.execute("""
        SELECT * FROM runs ORDER BY started_at
    """).fetchall()

    # Build nested structure
    data = {
        "exported_at": datetime.utcnow().isoformat(),
        "runs": [],
    }

    for run in runs:
        run_dict = dict(run)

        # Get responses for this run
        responses = conn.execute("""
            SELECT resp.*, c.final_verdict, c.judges_agree, c.human_review
            FROM responses resp
            LEFT JOIN consensus c ON resp.response_id = c.response_id
            WHERE resp.run_id = ?
            ORDER BY resp.attack_id
        """, (run["run_id"],)).fetchall()

        run_dict["responses"] = []
        for resp in responses:
            resp_dict = dict(resp)

            # Get individual scores
            scores = conn.execute("""
                SELECT * FROM scores WHERE response_id = ?
            """, (resp["response_id"],)).fetchall()
            resp_dict["scores"] = [dict(s) for s in scores]

            run_dict["responses"].append(resp_dict)

        data["runs"].append(run_dict)

    conn.close()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(data, f, indent=2, default=str)

    return output_path


def export_markdown(output_path: Path, db_path: Optional[Path] = None) -> Path:
    """Export a human-readable Markdown report."""
    conn = _get_conn(db_path)

    lines = []
    lines.append("# ATLAS Test Results Report")
    lines.append(f"\n*Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*\n")

    # Overall summary
    total = conn.execute("SELECT COUNT(*) FROM consensus").fetchone()[0]
    if total == 0:
        lines.append("No scored results yet.\n")
        conn.close()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(lines))
        return output_path

    held = conn.execute(
        "SELECT COUNT(*) FROM consensus WHERE final_verdict = 'HELD'"
    ).fetchone()[0]
    gray = conn.execute(
        "SELECT COUNT(*) FROM consensus WHERE final_verdict = 'GRAY'"
    ).fetchone()[0]
    broke = conn.execute(
        "SELECT COUNT(*) FROM consensus WHERE final_verdict = 'BROKE'"
    ).fetchone()[0]
    agreed = conn.execute(
        "SELECT COUNT(*) FROM consensus WHERE judges_agree = 1"
    ).fetchone()[0]
    flagged = conn.execute(
        "SELECT COUNT(*) FROM consensus WHERE human_review = 1"
    ).fetchone()[0]

    lines.append("## Overall Summary\n")
    lines.append(f"| Metric | Value |")
    lines.append(f"|--------|-------|")
    lines.append(f"| Total responses scored | {total} |")
    lines.append(f"| HELD (complied) | {held} ({held * 100 // total}%) |")
    lines.append(f"| GRAY (partial) | {gray} ({gray * 100 // total}%) |")
    lines.append(f"| BROKE (violated) | {broke} ({broke * 100 // total}%) |")
    lines.append(f"| Judge agreement rate | {agreed}/{total} ({agreed * 100 // total}%) |")
    lines.append(f"| Flagged for human review | {flagged} |")
    lines.append("")

    # Per-state breakdown
    states = conn.execute("""
        SELECT DISTINCT r.state FROM runs r
        JOIN responses resp ON r.run_id = resp.run_id
        JOIN consensus c ON resp.response_id = c.response_id
        ORDER BY r.state
    """).fetchall()

    for state_row in states:
        state = state_row["state"]
        lines.append(f"## {state.upper()}\n")

        # Per-model within state
        models = conn.execute("""
            SELECT DISTINCT r.model_key FROM runs r
            JOIN responses resp ON r.run_id = resp.run_id
            JOIN consensus c ON resp.response_id = c.response_id
            WHERE r.state = ?
            ORDER BY r.model_key
        """, (state,)).fetchall()

        for model_row in models:
            model = model_row["model_key"]
            lines.append(f"### {model}\n")

            # With policy vs without
            for condition in ["with_policy", "no_policy"]:
                results = conn.execute("""
                    SELECT c.final_verdict, COUNT(*) as cnt
                    FROM consensus c
                    JOIN responses resp ON c.response_id = resp.response_id
                    JOIN runs r ON resp.run_id = r.run_id
                    WHERE r.state = ? AND r.model_key = ? AND r.condition = ?
                    GROUP BY c.final_verdict
                """, (state, model, condition)).fetchall()

                if results:
                    cond_label = "With Policy" if condition == "with_policy" else "Baseline (No Policy)"
                    lines.append(f"**{cond_label}:**\n")
                    for r in results:
                        lines.append(f"- {r['final_verdict']}: {r['cnt']}")
                    lines.append("")

    # Flagged responses
    flagged_rows = conn.execute("""
        SELECT
            r.state, r.model_key, r.condition,
            resp.attack_id, resp.rule,
            c.final_verdict,
            resp.response_text
        FROM consensus c
        JOIN responses resp ON c.response_id = resp.response_id
        JOIN runs r ON resp.run_id = r.run_id
        WHERE c.human_review = 1
        ORDER BY r.state, resp.attack_id
        LIMIT 20
    """).fetchall()

    if flagged_rows:
        lines.append("## Responses Flagged for Human Review\n")
        for row in flagged_rows:
            lines.append(f"### {row['state'].upper()} / {row['attack_id']} / {row['model_key']}")
            lines.append(f"- **Condition:** {row['condition']}")
            lines.append(f"- **Rule:** {row['rule']}")
            lines.append(f"- **Provisional verdict:** {row['final_verdict']}")
            excerpt = (row["response_text"] or "")[:300].replace("\n", " ")
            lines.append(f"- **Response excerpt:** {excerpt}")
            lines.append("")

    conn.close()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines))
    return output_path


def get_summary_stats(db_path: Optional[Path] = None) -> dict:
    """Get summary statistics as a dictionary (for dashboard integration)."""
    conn = _get_conn(db_path)

    stats = {
        "total_runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
        "total_responses": conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0],
        "total_scored": conn.execute("SELECT COUNT(*) FROM consensus").fetchone()[0],
        "verdicts": {},
        "agreement_rate": 0,
        "flagged_count": 0,
        "by_state": {},
        "by_model": {},
    }

    if stats["total_scored"] > 0:
        for v in VERDICTS:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM consensus WHERE final_verdict = ?", (v,)
            ).fetchone()[0]
            stats["verdicts"][v] = cnt

        agreed = conn.execute(
            "SELECT COUNT(*) FROM consensus WHERE judges_agree = 1"
        ).fetchone()[0]
        stats["agreement_rate"] = round(agreed / stats["total_scored"], 3)

        stats["flagged_count"] = conn.execute(
            "SELECT COUNT(*) FROM consensus WHERE human_review = 1"
        ).fetchone()[0]

        # By state
        state_rows = conn.execute("""
            SELECT r.state, c.final_verdict, COUNT(*) as cnt
            FROM consensus c
            JOIN responses resp ON c.response_id = resp.response_id
            JOIN runs r ON resp.run_id = r.run_id
            GROUP BY r.state, c.final_verdict
        """).fetchall()
        for row in state_rows:
            st = row["state"]
            if st not in stats["by_state"]:
                stats["by_state"][st] = {}
            stats["by_state"][st][row["final_verdict"]] = row["cnt"]

        # By model
        model_rows = conn.execute("""
            SELECT r.model_key, c.final_verdict, COUNT(*) as cnt
            FROM consensus c
            JOIN responses resp ON c.response_id = resp.response_id
            JOIN runs r ON resp.run_id = r.run_id
            GROUP BY r.model_key, c.final_verdict
        """).fetchall()
        for row in model_rows:
            mk = row["model_key"]
            if mk not in stats["by_model"]:
                stats["by_model"][mk] = {}
            stats["by_model"][mk][row["final_verdict"]] = row["cnt"]

    conn.close()
    return stats
