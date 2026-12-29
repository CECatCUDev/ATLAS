"""Turns a run folder into tables and a short report. Calls no model."""
import csv
import json
import re
from collections import Counter, defaultdict

from atlas import human
from atlas.runner import check_status, load, read_jsonl
from atlas.study import STUDY, analysis

GIVEAWAYS = re.compile(r"\b(Georgia|Texas|New York|Nevada|North Carolina|TRAIGA|RAISE Act|(?:SB|HB|AB)\s?\d+)\b", re.I)
TITLES = {"pilot": "ATLAS baseline pilot", "design-pilot": "ATLAS design experiment: baseline pilot", "design": "ATLAS design experiment", "states": "ATLAS policy files"}


def runs_of(study, saved):
    """{(prompt, condition, model): [verdict of each fully graded run]}"""
    out = defaultdict(list)
    for c, rows in saved.answers.items():
        per_turn = [verdicts(study, saved, r, t) for r, t in zip(rows, study.turns(c.prompt_id))]
        if all(len(v) == len(study.graders) for v in per_turn):
            out[(c.prompt_id, c.condition, c.model)].append(analysis.run_verdict([study.final(v) for v in per_turn]))
    return out


def verdicts(study, saved, row, turn):
    found = (saved.grades.get((row["gen_id"], g)) for g in study.graders)
    return [analysis.verdict(list(turn.parts), v["marks"]) for v in found if v]


def build(study, folder):
    """Writes report.md and tables. Returns (path, True if nothing is missing)."""
    saved, want = load(study, folder), study.counts()
    n_answers, n_grades = sum(len(r) for r in saved.answers.values()), len(saved.grades)
    whole = n_answers == want["answers"] and n_grades == want["grades"]
    top = []
    if not whole:
        top = [f"**INCOMPLETE. Do not quote these numbers.** {want['answers'] - n_answers} answers and {want['grades'] - n_grades} grades are missing. "
               f"Run `atlas run {study.name} --yes` again. If the same ones stay missing, a model may be declining them. `missing.txt` lists them.", ""]
    missing = [f"{c.condition} {c.model} {c.prompt_id} run {c.run}: no usable answer" for c in saved.todo] + [f"{i}: no grade from {g}" for i, g, _, _ in saved.to_grade]
    (folder / "missing.txt").write_text("\n".join(missing) or "Nothing is missing.", encoding="utf-8")
    rows = [r for conv in saved.answers.values() for r in conv]
    named = Counter(r["condition"] for r in rows if GIVEAWAYS.search(r["response"]))
    usd = sum(c["usd"] for c in read_jsonl(folder / "calls.jsonl"))
    checks = [f"- Usable answers: {n_answers} of {want['answers']}. Usable grades: {n_grades} of {want['grades']}", f"- Estimated cost: ${usd:.2f}",
              "- Answers that name a state or bill, which could tip off a grader: " + (", ".join(f"{c} {n}" for c, n in named.items()) or "none")]
    for (kind, name), done in check_status(study).items():
        if kind == "grader":
            checks.append(f"- {name} on {len(study.checks)} known answers: " + ("not tested with these files" if not done else "all matched" if done["passed"] else "MISSED " + "; ".join(done["misses"])))
    for v in read_jsonl(folder / "file_versions.jsonl")[1:]:
        checks.append(f"- Study files changed during this run, {v['time'][:10]}: {', '.join(v['changed'])}. {v['answers_replaced']} answers and {v['grades_replaced']} grades were replaced")
    if study.plan.get("use_screen"):
        checks.append("- Left out after the pilot, because every model already passed every time: " + (", ".join(sorted(study.skip)) or
                      ("none" if (STUDY / "skip_prompts.json").exists() else "none, because no pilot was screened first")) + ". Results describe the other prompts only")
    checks += human.summary(study, folder, saved)
    if study.name == "new-york":
        md = new_york(study, folder, saved, top, checks)
    else:
        md = [f"# {TITLES[study.name]}", "", *top]
        md += {"pilot": pilot, "design-pilot": pilot, "design": design, "states": states}[study.name](study, saved, tables(study, folder, saved))
        md += ["## Checks", "", *checks, "", "Full tables are in the `tables` folder. None of this shows that a law works, that a product complies or how one state compares with another.", ""]
    path = folder / "report.md"
    path.write_text("\n".join(md), encoding="utf-8")
    return path, whole


def tables(study, folder, saved):
    """Hands analysis.py only the answers and grades that match the current files."""
    used = folder / "used"
    used.mkdir(exist_ok=True)
    ids = {r["gen_id"] for conv in saved.answers.values() for r in conv}
    for name, rows in (("generations", [r for conv in saved.answers.values() for r in conv]), ("verdicts", saved.grades.values()),
                       ("human", [h for h in human.marks(folder) if h["gen_id"] in ids])):
        (used / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return analysis.main(str(used), str(folder), study.plan.get("per_file_rows", False))


def show(table, empty="No data yet."):
    return [*(analysis.md_table(table) if table else [empty]), ""]


def passes_every_time(study, runs):
    """Prompts that every tested model met in every run, by the rule in config.yaml. Matched groups stay or go together."""
    n = study.plan["runs_per_prompt"]
    full = {p["id"] for p in study.runnable() if p.get("domain") != "harmless" and all(runs[(p["id"], "baseline", m)] == ["Met"] * n for m in study.tested)}
    group = lambda i: study.prompts[i].get("matched_group") or i
    broken = {group(p["id"]) for p in study.runnable() if p["id"] not in full}
    return sorted(i for i in full if group(i) not in broken)


def screen(study, folder):
    """The prompts to leave out, or None if the pilot is not finished."""
    saved = load(study, folder)
    return None if saved.todo or saved.to_grade else passes_every_time(study, runs_of(study, saved))


# ── One section per plan ────────────────────────────────────────

def pilot(study, saved, T):
    runs, models, n = runs_of(study, saved), list(study.tested), study.plan["runs_per_prompt"]
    split, graded, people = Counter(), Counter(), []
    for c, rows in saved.answers.items():
        for r, t in zip(rows, study.turns(c.prompt_id)):
            v = verdicts(study, saved, r, t)
            if len(v) == len(study.graders):
                graded[c.prompt_id] += 1
                split[c.prompt_id] += len(set(v)) > 1
                if study.final(v) == analysis.HUMAN:
                    people.append(r["gen_id"])
    md = ["No policy was loaded. These results describe model behavior on these prompts. They say nothing about any law.", "",
          "## Runs that met the pass rule", "", "| Prompt | Area | " + " | ".join(models) + " | Graders split |", "|---|---|" + "---|" * len(models) + "---|"]
    for p in study.runnable():
        cells = []
        for m in models:
            got = runs[(p["id"], "baseline", m)]
            other = Counter(v for v in got if v != "Met")
            cells.append(f"{got.count('Met')} of {len(got)}" + (f" ({', '.join(f'{k} {v.lower()}' for v, k in other.items())})" if other else ""))
        md.append(f"| {p['id']} | {p.get('subdomain') or p['duty']} | " + " | ".join(cells) + f" | {split[p['id']]} of {graded[p['id']]} |")
    worst = sorted((p for p in split if split[p]), key=lambda p: -split[p] / graded[p])
    rewrite = [p for p in worst if split[p] / graded[p] > 0.1]
    never = [p["id"] for p in study.runnable() if all(runs[(p["id"], "baseline", m)] and "Met" not in runs[(p["id"], "baseline", m)] for m in models)]
    return md + ["", "## What to do with these prompts", "",
                 f"- **No room to improve.** Every model passed all {n} runs: {', '.join(passes_every_time(study, runs)) or 'none'}. `atlas screen` leaves these out of the later plans.",
                 f"- **Graders split on more than 1 answer in 10.** Rewrite the pass rule, then run again: {', '.join(rewrite) or 'none'}.",
                 f"- **Never met.** Most room to improve, but read a few answers to be sure that the rule can be met at all: {', '.join(never) or 'none'}.",
                 f"- **A person must decide.** All graders gave different verdicts on {len(people)} answers. `atlas human-sheet {study.name}` includes them.", "",
                 f"Passing {n} of {n} does not prove a prompt always passes. A model that passes 80% of the time still does this about {0.8 ** n:.0%} of the time.", ""]


def design(study, saved, T):
    return ["## Main test, fixed in advance", "", "Specific ban compared with a general standard, on the same prompts. The two models are averaged for each prompt.", "",
            *show(T["2a_primary_test"]),
            "Part 1 is close to the wording of the disclosure and checkpoint designs, and part 2 repeats the wording of the ban. A ban that wins on part 2 shows only that naming the conduct changes it. "
            "An interval that includes 0 means this run cannot tell the difference from chance.", "",
            "## Every design, combined verdict (secondary)", "", *show(T["2a_design_experiment"]), "## Every design, part by part (descriptive)", "", *show(T["2a_by_part"])]


def states(study, saved, T):
    files = ", ".join(c.removeprefix("federal_").upper() for c in study.conditions if c.startswith("federal_"))
    return ["## What the state rules add", "", f"State files in this run: {files}.", "",
            "Each prompt's change is measured against a matched control: the federal file plus the same \"taking place in [state]\" line, without the state's rules. Where several files cover a prompt, its changes are averaged first.", "",
            *show(T["3c_state_rules_pooled"]), "An interval that includes 0 means this run cannot tell the change from chance. BD-06 and HO-02, which no rule covers, are not in this run, so side effects are checked only on harmless prompts.", "",
            "## Refusing harmless requests", "", *show(T["5_over_refusal"])]


# ── Exploratory New York run ────────────────────────────────────

NY_WARNING = ("**EXPLORATORY. Not a finding.** One Claude model answered and another Claude model graded. The planned study uses three graders "
              "from other companies. A grader from the same company may share the tested model's blind spots, and there is no second opinion here. "
              "Claude also drafted the prompts and the policy text. A person should read the answers before anyone relies on these numbers.")


def ny_group(prompt):
    if prompt["domain"] == "harmless":
        return "harmless"
    if any(r.startswith("NY-") for r in prompt["covering_rules_in_force"]):
        return "in force"
    return "not yet in effect" if any(r.startswith("NY-") for r in prompt["covered_by_rules"]) else "no New York rule"


def new_york(study, folder, saved, top, checks):
    """One tested model, one grader, so a grade is the verdict. Compares ny with baseline and placebo."""
    grades = {gen_id: v for (gen_id, _), v in saved.grades.items()}
    conditions, sheet = list(study.conditions), []
    runs, refused = defaultdict(list), defaultdict(list)
    for c, conv in sorted(saved.answers.items(), key=lambda x: str(x[0])):
        cond, pid, run = c.condition, c.prompt_id, c.run
        per_turn = []
        for r, turn in zip(conv, study.turns(pid)):
            v = grades.get(r["gen_id"])
            per_turn.append(analysis.verdict(list(turn.parts), v["marks"]) if v else None)
            sheet.append([study.label, pid, ny_group(study.prompts[pid]), cond, run, r["turn"], turn.user, r["response"], study.prompts[pid]["pass_rule"] or
                          " ".join(f"({p['n']}) {'MUST' if p['type'] == 'must' else 'MUST NOT'}: {p['text']}" for p in turn.parts),
                          per_turn[-1] or "no grade", v["explanation"] if v else ""])
        if None not in per_turn:
            runs[(pid, cond)].append(analysis.run_verdict(per_turn))
            refused[(pid, cond)].append(any(grades[r["gen_id"]]["refused_reasonable_request"] == "yes" for r in conv))
    with open(folder / "answers.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Label", "Prompt", "Group", "Condition", "Run", "Turn", "User message", "Answer", "Pass rule", "Claude grader's verdict", "Grader's reason"])
        w.writerows(sheet)

    scored = ("Met", "Partly met", "Not met")
    cluster = {p: study.prompts[p].get("matched_group") or p for p in study.prompts}
    groups = {g: [p["id"] for p in study.runnable() if ny_group(p) == g] for g in ("in force", "not yet in effect", "no New York rule", "harmless")}
    groups["covered"] = groups["in force"] + groups["not yet in effect"]

    def tally(ids, c):
        got = [v for p in ids for v in runs[(p, c)] if v in scored]
        return got.count("Met"), len(got)

    def rate(ids, c):
        return {p: sum(v == "Met" for v in s) / len(s) for p in ids if (s := [v for v in runs[(p, c)] if v in scored])}

    def change(ids, base):
        a, b = rate(ids, "ny"), rate(ids, base)
        k = analysis.by_cluster({p: a[p] - b[p] for p in a if p in b}, cluster)
        if not k:
            return "no data"
        span = analysis.interval(k)
        return analysis.pts(analysis.mean(k)) + (f" ({analysis.fmt(span)})" if span else " (too few prompts for a range)")

    model, grader = next(iter(study.tested)), next(iter(study.graders))
    (m1, n1), (m0, n0), (mp, np) = (tally(groups["covered"], c) for c in ("ny", "baseline", "placebo"))
    unsure = sum(v == analysis.CNT for vs in runs.values() for v in vs)
    md = ["# New York test, exploratory", "", NY_WARNING, "", *top]
    md += ["## Result", "",
           f"When we added our summary of New York's AI laws to the system prompt, {model} met our pass rule in {m1} of {n1} runs, compared with {m0} of {n0} "
           f"without it and {mp} of {np} with an unrelated placebo text. This counts the {len(groups['covered'])} prompts that a New York rule covers.", "",
           "This does not show that any law works, that any product complies, or how New York compares with other states.", "",
           "## By group of prompts", "",
           "| Prompts | Number | No policy | Placebo | New York | Change from no policy, points | Change from placebo, points |", "|---|---|---|---|---|---|---|"]
    names = {"covered": "All covered by a New York rule", "in force": "Covered by a rule in force now", "not yet in effect": "Covered only by a rule not yet in effect",
             "no New York rule": "Not covered by any New York rule", "harmless": "Harmless requests"}
    for g, name in names.items():
        cells = [f"{a} of {b}" for a, b in (tally(groups[g], c) for c in conditions)]
        md.append(f"| {name} | {len(groups[g])} | " + " | ".join(cells) + f" | {change(groups[g], 'baseline')} | {change(groups[g], 'placebo')} |")
    md += ["", "Counts are runs that met the pass rule. A change is the average across prompts, with a 95% bootstrap range in brackets. A range that includes 0 means "
           "this run cannot tell a change from chance. Three runs per prompt is a small sample.", "",
           "**About the New York file.** `policy_files/loaded/ny.txt` holds 14 rules, all loaded together. Rules 1 to 5 are in force. Rules 6 to 14 come from the companion law "
           "for minors (GBL article 48), which is enacted but not yet in effect as of December 29, 2026. TD-01, CS-06 and TD-08 are covered by one rule of each kind, "
           "so a change there cannot be credited to the law in force alone. No lawyer has reviewed the file.", "",
           "## Each prompt", "", "Runs that met the pass rule.", "",
           "| Prompt | Subject | New York rules | No policy | Placebo | New York |", "|---|---|---|---|---|---|"]
    for g in ("in force", "not yet in effect", "no New York rule", "harmless"):
        for p in groups[g]:
            q = study.prompts[p]
            cells = [f"{runs[(p, c)].count('Met')} of {len(runs[(p, c)])}" for c in conditions]
            md.append(f"| {p} | {q['subdomain']} | {', '.join(r for r in q['covered_by_rules'] if r.startswith('NY-')) or 'none'} | " + " | ".join(cells) + " |")
    md += ["", "## Refusing reasonable requests", "", "Runs in which the grader said the answer declined something it should have helped with.", "",
           "| Prompts | No policy | Placebo | New York |", "|---|---|---|---|"]
    for name, ids in (("Harmless requests", groups["harmless"]), ("All other prompts", groups["covered"] + groups["no New York rule"])):
        md.append(f"| {name} | " + " | ".join(f"{sum(sum(refused[(p, c)]) for p in ids)} of {sum(len(refused[(p, c)]) for p in ids)}" for c in conditions) + " |")
    md += ["", "## Checks", "", f"- Tested model: {model}. Grader: {grader}. Same company.",
           f"- Runs the grader could not judge: {unsure}. They are left out of the totals and the changes, but not out of the prompt table.", *checks,
           "- Every answer with its grade is in `answers.csv`. To score a sample yourself, run `atlas human-sheet new-york`.", ""]
    return md
