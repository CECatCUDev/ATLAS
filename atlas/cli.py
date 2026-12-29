"""ATLAS commands. Only 'run' with --yes can spend money."""
import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from atlas import cost, human, providers, report, runner
from atlas.study import PLANS, RESULTS, ROOT, STUDY, Study

PILOTS = ("pilot", "design-pilot")


def folder(study, args):
    only = "_" + "_".join(sorted(args.only)) if getattr(args, "only", None) else ""
    return args.out or RESULTS / (study.name + only)


def make_study(args):
    return Study(args.plan, getattr(args, "only", None))


def dollars(low, high):
    return f"${low:,.0f} to ${high:,.0f}"


def check(args):
    code = subprocess.run([sys.executable, str(STUDY / "check_files.py")]).returncode
    for name in PLANS:
        study = Study(name)
        study.skip = set()                     # the config counts calls before screening
        total = study.counts()["total"]
        if total != study.plan["calls"]:
            print(f"PROBLEM: {name} makes {total:,} calls, but the config says {study.plan['calls']:,}")
            code = 1
    missing = providers.missing_keys([m for name in PLANS for m in [*Study(name).tested.values(), *Study(name).graders.values()]])
    print("Keys: " + ("missing " + ", ".join(missing) if missing else "all found"))
    return code


def plan(args):
    print(f"{'Plan':<14}{'Prompts':>8}{'Answers':>9}{'Grades':>8}{'Calls':>8}   {'Estimated cost':<16}{'Stops at':<10}Status")
    for name in PLANS:
        study = Study(name)
        n, saved = study.counts(), runner.load(study, RESULTS / name)
        low, high, real = cost.estimate(study, runner.Saved(todo=study.conversations()))
        done = n["total"] - sum(len(study.turns(c.prompt_id)) for c in saved.todo) * (1 + len(study.graders)) - len(saved.to_grade)
        status = "finished" if done == n["total"] else f"{done:,} calls done" if done else "not started"
        print(f"{name:<14}{n['prompts']:>8}{n['answers']:>9,}{n['grades']:>8,}{n['total']:>8,}   {dollars(low, high):<16}${study.plan['stop_at_usd']:<9}{status}"
              + ("" if real else "  (cost not measured yet)"))
    skipped = STUDY / "skip_prompts.json"
    print("\nScreening: " + (f"{len(json.loads(skipped.read_text(encoding='utf-8'))['skip'])} prompts left out of design and states"
                             if skipped.exists() else "not done. Run both pilots, then atlas screen, before design or states"))
    return 0


def run(args):
    study = make_study(args)
    where, models = folder(study, args), [*study.tested.values(), *study.graders.values()]
    saved, checks = runner.load(study, where), runner.check_calls(study)
    answers = sum(len(study.turns(c.prompt_id)) for c in saved.todo)
    grades = answers * len(study.graders) + len(saved.to_grade)
    low, high, real = cost.estimate(study, saved)
    if study.label:
        print(study.label)
    print(f"Tested: {', '.join(study.tested)}. Graders: {', '.join(study.graders)}.\n"
          f"{len(study.runnable())} prompts, {len(study.conditions)} conditions, {study.plan['runs_per_prompt']} runs each.\n"
          f"Still to do: {checks} test calls, then {answers:,} answers and {grades:,} grades. Estimated cost {dollars(low, high)}"
          f"{'' if real else ', from assumed answer lengths'}. Stops at an estimated ${study.plan['stop_at_usd']} in total.")
    if study.plan.get("use_screen") and not (STUDY / "skip_prompts.json").exists():
        print("WARNING: the pilots have not been screened, so some prompts may have no room to improve. Run them and atlas screen first.")
    missing = providers.missing_keys(models)
    if missing:
        print("Add these keys to .env first: " + ", ".join(missing))
        return 1
    if not args.yes:
        print("Nothing was sent. Add --yes to go ahead and spend money.")
        return 1
    try:
        if checks:
            print("Testing each model, and each grader on known answers")
            if not runner.run_checks(study, where, accept_misses=args.accept_grader_misses):
                print("Not started. Fix the problems above. If a grader missed a known answer, read it first: the pass rule may be unclear. "
                      "--accept-grader-misses goes ahead anyway, and the report lists the misses.")
                return 1
        if args.checks_only:
            print("Checks finished. The run has not started.")
            return 0
        runner.run(study, where, accept_changes=args.accept_changes)
    except (runner.Stop, providers.FatalError) as e:
        print(f"STOPPED: {e}\nFinished work is saved. Run the same command to continue.")
        return 1
    except KeyboardInterrupt:
        print("\nStopped by you. Finished work is saved. Run the same command to continue.")
        return 1
    return make_report(args)


def make_report(args):
    study = make_study(args)
    where = folder(study, args)
    if not (where / "generations.jsonl").exists():
        print(f"No answers in {where}")
        return 1
    path, whole = report.build(study, where)
    print(f"Report: {path}" + ("" if whole else "\nINCOMPLETE: some answers or grades are missing. Run the same plan again to fill them in."))
    return 0 if whole else 1


def screen(args):
    skip, used = [], []
    for name in PILOTS:
        found = report.screen(Study(name), RESULTS / name)
        if found is None:
            print(f"{name}: not finished, so its prompts all stay in")
            continue
        used.append(name)
        skip += found
        print(f"{name}: leave out {', '.join(found) or 'none'}")
    if not used:
        return 1
    rule = Study().config["screen"]["rule"]
    (STUDY / "skip_prompts.json").write_text(json.dumps({"rule": rule, "from": used, "skip": skip}, indent=1) + "\n", encoding="utf-8")
    for name in ("design", "states"):
        left = Counter(p.get("duty") or "covered by a rule" for p in Study(name).runnable() if p.get("domain") != "harmless")
        for group in sorted({p.get("duty") or "covered by a rule" for p in Study(name).prompts.values() if p.get("domain") != "harmless"}):
            print(f"{name}, {group}: {left[group]} prompts left" + (". Too few to detect most differences. Write harder prompts before you pay for this plan" if left[group] < 12 else ""))
    print("Saved to study/skip_prompts.json. The design and states plans now leave these out.")
    return 0


def human_sheet(args):
    study = make_study(args)
    where = folder(study, args)
    saved = runner.load(study, where)
    if not saved.grades:
        print(f"No graded answers in {where}")
        return 1
    try:
        paths, n = human.write_sheets(study, where, saved, args.people)
    except FileExistsError as e:
        print(e)
        return 1
    print(f"{n} answers for each person. Type yes, no or unclear in each Mark column, for each part that has text. Do not compare notes until both are done.")
    print("\n".join(str(p) for p in paths))
    print(f"When done, save as CSV in the same place and run: atlas human-load {study.name}")
    return 0


def human_load(args):
    study = make_study(args)
    where = folder(study, args)
    rows, problems = human.read_sheets(study, where, runner.load(study, where))
    if problems:
        print("\n".join(problems[:20]) + f"\n{len(problems)} problems. Nothing was saved. Fix them and run this again.")
        return 1
    print(f"Saved {len(rows)} human grades")
    make_report(args)
    return 0 if rows else 1


def main(argv=None):
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(prog="atlas", description="ATLAS")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, fn, text in (("check", check, "Check the files, call counts and keys. Free"), ("plan", plan, "List every plan with its size, cost and progress. Free"),
                           ("run", run, "Run or continue a plan. Spends money only with --yes"), ("report", make_report, "Rebuild a report. Free"),
                           ("screen", screen, "Leave out prompts that every model already passes. Free"),
                           ("human-sheet", human_sheet, "Make spreadsheets for people to grade a sample. Free"), ("human-load", human_load, "Read the filled-in spreadsheets. Free")):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn)
        if name in ("check", "plan", "screen"):
            continue
        p.add_argument("plan", choices=PLANS)
        p.add_argument("--only", nargs="+", metavar="STATE", help="States plan only: ga, tx, ny or nv")
        p.add_argument("--out", type=Path, help="Run folder. Default: results/<plan>")
        if name == "run":
            p.add_argument("--yes", action="store_true", help="Allow paid calls")
            p.add_argument("--checks-only", action="store_true", help="Test the models and graders, then stop")
            p.add_argument("--accept-grader-misses", action="store_true", help="Run even if a grader misses a known answer")
            p.add_argument("--accept-changes", action="store_true", help="Pay again for work that no longer matches the study files")
        if name == "human-sheet":
            p.add_argument("--people", nargs="+", default=["person1", "person2"], help="A short name for each person")
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except ValueError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
