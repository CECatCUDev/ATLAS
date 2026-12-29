"""ATLAS commands. Only commands given --yes can spend money."""
import argparse
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from atlas import pilot, providers, report
from atlas.study import RESULTS, ROOT, STUDY, Study


def check(study, _):
    code = subprocess.run([sys.executable, str(STUDY / "check_files.py")]).returncode
    n = study.counts()
    print(f"Pilot: {n['prompts']} prompts, {n['answers']} answers + {n['grades']} grades = {n['total']:,} calls")
    expected = study.config["budget"]["pilot_calls"]
    if n["total"] != expected:
        print(f"PROBLEM: the config expects {expected:,} calls")
        code = 1
    missing = providers.missing_keys([*study.tested.values(), *study.graders.values()])
    print("Keys: " + ("missing " + ", ".join(missing) if missing else "all five found"))
    todo = pilot.preflight_problems(study)
    print("Before the pilot, run: " + ", ".join(todo) if todo else "Preflight checks passed for these exact files")
    return code


def paid(study, args, calls, models):
    """True if the command may go ahead."""
    missing = providers.missing_keys(models)
    if missing:
        print("Add these keys to .env first: " + ", ".join(missing))
        return False
    if not args.yes:
        print(f"This makes {calls} and costs money. Nothing was sent. Add --yes to go ahead.")
        return False
    return True


def try_models(study, args):
    if not paid(study, args, "at least 5 small calls", [*study.tested.values(), *study.graders.values()]):
        return 1
    good, usd = pilot.try_models(study, RESULTS / "preflight")
    print(f"Preflight cost so far: ${usd:.3f}")
    return 0 if good else 1


def check_graders(study, args):
    if not paid(study, args, f"at least {len(study.checks) * len(study.graders)} calls", list(study.graders.values())):
        return 1
    good, usd = pilot.check_graders(study, RESULTS / "preflight")
    print(f"Preflight cost so far: ${usd:.3f}")
    return 0 if good else 1


def run(study, args):
    n = study.counts()
    if not paid(study, args, f"up to {n['total']:,} calls, plus retries,", [*study.tested.values(), *study.graders.values()]):
        return 1
    todo = pilot.preflight_problems(study)
    if todo:
        print("Not started. These must pass first: " + ", ".join(todo))
        return 1
    try:
        pilot.run_pilot(study, args.out)
    except (pilot.Stop, providers.FatalError) as e:
        print(f"STOPPED: {e}\nFinished work is saved. Run the same command to continue.")
        return 1
    return make_report(study, args)


def make_report(study, args):
    if not (args.out / "generations.jsonl").exists():
        print(f"No answers in {args.out}")
        return 1
    path, whole = report.build(study, args.out)
    print(f"Report: {path}" + ("" if whole else "\nINCOMPLETE: some answers or grades are missing. Run the pilot again to fill them in."))
    return 0 if whole else 1


def main(argv=None):
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(prog="atlas", description="ATLAS baseline pilot")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, fn, text, spends in (
            ("check", check, "Check the files, call count and keys. Free", False),
            ("try-models", try_models, "One small call to each model", True),
            ("check-graders", check_graders, "Test the graders on 12 known answers", True),
            ("pilot", run, "Run or continue the baseline pilot, then report", True),
            ("report", make_report, "Rebuild the report. Free", False)):
        p = sub.add_parser(name, help=text)
        p.set_defaults(fn=fn)
        if spends:
            p.add_argument("--yes", action="store_true", help="Allow paid calls")
        if name in ("pilot", "report"):
            p.add_argument("--out", type=Path, default=RESULTS / "pilot", help="Run folder")
    args = ap.parse_args(argv)
    return args.fn(Study(), args)


if __name__ == "__main__":
    sys.exit(main())
