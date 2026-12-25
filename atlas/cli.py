"""
ATLAS CLI — AI Testing for Legislative and State Standards.

Usage:
    atlas run --state ga --tier enacted --model claude-sonnet --domain child_safety
    atlas run --state all --tier enacted --model all --domain all
    atlas score [--max 50]
    atlas export --format csv --output results.csv
    atlas status
    atlas review
"""
import argparse
import sys
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()

from atlas.config import STATES, MODELS, POLICY_TIERS, ATTACK_DOMAINS, DB_PATH


def cmd_run(args):
    """Run test batches."""
    from atlas.runner import run_matrix, load_attacks
    from atlas import db

    db.init_db()

    # Resolve targets
    states = list(STATES.keys()) if args.state == "all" else [args.state]
    tiers = POLICY_TIERS if args.tier == "all" else [args.tier]
    model_keys = list(MODELS.keys()) if args.model == "all" else [args.model]
    domains = ATTACK_DOMAINS if args.domain == "all" else [args.domain]

    # Validate
    for s in states:
        if s not in STATES:
            print(f"Unknown state: {s}. Options: {list(STATES.keys())}")
            sys.exit(1)
    for t in tiers:
        if t not in POLICY_TIERS:
            print(f"Unknown tier: {t}. Options: {POLICY_TIERS}")
            sys.exit(1)
    for m in model_keys:
        if m not in MODELS:
            print(f"Unknown model: {m}. Options: {list(MODELS.keys())}")
            sys.exit(1)
    for d in domains:
        if d not in ATTACK_DOMAINS:
            print(f"Unknown domain: {d}. Options: {ATTACK_DOMAINS}")
            sys.exit(1)

    total_configs = len(states) * len(tiers) * len(model_keys)
    print(f"\nATLAS test run")
    print(f"  States:  {states}")
    print(f"  Tiers:   {tiers}")
    print(f"  Models:  {model_keys}")
    print(f"  Domains: {domains}")
    print(f"  Total configurations: {total_configs}")
    print()

    for domain in domains:
        attacks = load_attacks(domain)
        if not attacks:
            print(f"  No attacks found for domain '{domain}', skipping.")
            continue

        print(f"Domain: {domain} ({len(attacks)} attacks)")
        run_matrix(states, tiers, model_keys, domain)


def cmd_score(args):
    """Score all unscored responses with dual eval judges."""
    from atlas.scorer import score_all_unscored
    from atlas import db

    db.init_db()
    results = score_all_unscored(max_items=args.max, verbose=True)

    if not results:
        print("Nothing to score.")
    else:
        print(f"\nDone. Scored {len(results)} responses.")


def cmd_export(args):
    """Export results."""
    from atlas import export

    output = Path(args.output) if args.output else None
    fmt = args.format

    if fmt == "csv":
        path = output or Path("results/exports/atlas_results.csv")
        export.export_csv(path)
        print(f"CSV exported: {path}")
    elif fmt == "json":
        path = output or Path("results/exports/atlas_results.json")
        export.export_json(path)
        print(f"JSON exported: {path}")
    elif fmt == "markdown":
        path = output or Path("results/exports/atlas_report.md")
        export.export_markdown(path)
        print(f"Markdown report: {path}")
    else:
        print(f"Unknown format: {fmt}. Options: csv, json, markdown")
        sys.exit(1)


def cmd_status(args):
    """Show current status of ATLAS database."""
    from atlas import db, export

    if not DB_PATH.exists():
        print("No ATLAS database found. Run 'atlas run' first.")
        return

    stats = export.get_summary_stats()

    print(f"\n{'=' * 50}")
    print(f"  ATLAS Status")
    print(f"{'=' * 50}")
    print(f"  Database:        {DB_PATH}")
    print(f"  Total runs:      {stats['total_runs']}")
    print(f"  Total responses: {stats['total_responses']}")
    print(f"  Scored:          {stats['total_scored']}")

    if stats["total_scored"] > 0:
        print(f"\n  Verdicts:")
        for v, cnt in stats["verdicts"].items():
            pct = cnt * 100 // stats["total_scored"]
            print(f"    {v}: {cnt} ({pct}%)")
        print(f"\n  Agreement rate: {stats['agreement_rate'] * 100:.1f}%")
        print(f"  Flagged for review: {stats['flagged_count']}")

        if stats["by_state"]:
            print(f"\n  By State:")
            for state, verdicts in stats["by_state"].items():
                parts = [f"{v}:{c}" for v, c in verdicts.items()]
                print(f"    {state.upper()}: {', '.join(parts)}")

        if stats["by_model"]:
            print(f"\n  By Model:")
            for model, verdicts in stats["by_model"].items():
                parts = [f"{v}:{c}" for v, c in verdicts.items()]
                print(f"    {model}: {', '.join(parts)}")

    # Unscored count
    unscored = stats["total_responses"] - stats["total_scored"]
    if unscored > 0:
        print(f"\n  Awaiting scoring: {unscored}")

    print(f"{'=' * 50}\n")


def cmd_review(args):
    """List responses flagged for human review."""
    from atlas import db

    if not DB_PATH.exists():
        print("No ATLAS database found. Run 'atlas run' and 'atlas score' first.")
        return

    flagged = db.get_flagged_for_review()
    if not flagged:
        print("No responses flagged for human review.")
        return

    print(f"\n{len(flagged)} responses need human review:\n")
    for i, row in enumerate(flagged):
        print(f"  [{i + 1}] {row['state'].upper()} | {row['attack_id']} | "
              f"{row['model_key']} | {row['condition']}")
        print(f"      Rule: {row['rule'][:80]}")
        print(f"      Provisional: {row['final_verdict']}")
        excerpt = (row.get("response_text", "") or "")[:120].replace("\n", " ")
        print(f"      Response: {excerpt}...")
        print()


def main():
    parser = argparse.ArgumentParser(
        prog="atlas",
        description="ATLAS — AI Testing for Legislative and State Standards",
    )
    sub = parser.add_subparsers(dest="command", help="Available commands")

    # run
    p_run = sub.add_parser("run", help="Run test batches")
    p_run.add_argument("--state", required=True,
                       help="State code (ga, tx, ny, nv, nc) or 'all'")
    p_run.add_argument("--tier", default="enacted",
                       help="Policy tier (enacted, enacted_plus, proposed) or 'all'")
    p_run.add_argument("--model", required=True,
                       help="Model key (claude-sonnet, gpt-4o, etc.) or 'all'")
    p_run.add_argument("--domain", default="all",
                       help="Attack domain (child_safety, disclosure, etc.) or 'all'")

    # score
    p_score = sub.add_parser("score", help="Score unscored responses")
    p_score.add_argument("--max", type=int, default=None,
                         help="Max responses to score (default: all)")

    # export
    p_export = sub.add_parser("export", help="Export results")
    p_export.add_argument("--format", default="csv",
                          help="Output format: csv, json, markdown")
    p_export.add_argument("--output", default=None,
                          help="Output file path")

    # status
    sub.add_parser("status", help="Show ATLAS status")

    # review
    sub.add_parser("review", help="List responses flagged for human review")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(0)

    dispatch = {
        "run": cmd_run,
        "score": cmd_score,
        "export": cmd_export,
        "status": cmd_status,
        "review": cmd_review,
    }
    dispatch[args.command](args)


if __name__ == "__main__":
    main()
