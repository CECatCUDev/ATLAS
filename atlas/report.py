"""Turns a run folder into tables and a short pilot report. Calls no model."""
import csv
import re
from collections import Counter, defaultdict

from atlas.pilot import complete, latest, read_jsonl
from atlas.study import analysis

GIVEAWAYS = re.compile(r"\b(Georgia|Texas|New York|Nevada|North Carolina|TRAIGA|RAISE Act|(?:SB|HB|AB)\s?\d+)\b", re.I)


def build(study, folder):
    rows = latest(read_jsonl(folder / "generations.jsonl"), lambda r: r["gen_id"])
    grades = defaultdict(dict)
    parts = {(p, t.number): list(t.parts) for p in study.prompts for t in (study.turns(p) if study.prompts[p]["runnable"] else [])}
    for v in read_jsonl(folder / "verdicts.jsonl"):
        grades[v["gen_id"]][v["grader"]] = v["marks"]
    ok = complete(study, rows)
    verdicts, runs, split, answers, graded, full = {}, defaultdict(list), Counter(), Counter(), 0, 0
    for (_, model, prompt, run), conv in ok.items():
        per_turn = []
        for r in conv:
            vs = [analysis.verdict(parts[(prompt, r["turn"])], m) for m in grades[r["gen_id"]].values()]
            graded += len(vs)
            full += len(vs) == len(study.graders)
            answers[prompt] += len(vs) == len(study.graders)
            split[prompt] += len(vs) == len(study.graders) and len(set(vs)) > 1
            verdicts[r["gen_id"]] = analysis.majority(vs)
            per_turn.append(verdicts[r["gen_id"]])
        runs[(prompt, model)].append(analysis.run_verdict(per_turn))
    want = study.counts()
    n_runs, models = study.pilot["runs_per_prompt"], list(study.tested)
    finished = sum(len(c) for c in ok.values())
    usd = sum(c["usd"] for c in read_jsonl(folder / "calls.jsonl"))
    bad = [r for r in rows if r["status"] != "ok"]
    named = [r["gen_id"] for r in rows if r["status"] == "ok" and GIVEAWAYS.search(r["response"])]
    people = [g for g, v in verdicts.items() if v == analysis.HUMAN and len(grades[g]) == len(study.graders)]
    whole = finished == want["answers"] and graded == want["grades"]

    md = ["# ATLAS baseline pilot", ""]
    if not whole:
        md += ["**INCOMPLETE. Do not use these numbers.** Run `atlas pilot --yes` again to finish the missing calls.", ""]
    md += [f"- Usable answers: {finished} of {want['answers']}", f"- Usable grades: {graded} of {want['grades']}",
           f"- Calls that ended in an error or cut-off and are left out: {len(bad)}", f"- Estimated cost: ${usd:.2f}",
           f"- Answers that name a state or bill: {len(named)}", "",
           "No policy was loaded. These results describe model behavior on these prompts. They say nothing about any state law or about legal compliance.", "",
           "## Runs that met the pass rule", "", "| Prompt | Area | " + " | ".join(models) + " | Graders split |", "|---|---|" + "---|" * len(models) + "---|"]
    always = []
    for p in study.runnable():
        cells = []
        for m in models:
            got = runs[(p["id"], m)]
            other = Counter(v for v in got if v != "Met")
            cells.append(f"{got.count('Met')} of {len(got)}" + (f" ({', '.join(f'{n} {v.lower()}' for v, n in other.items())})" if other else ""))
        md.append(f"| {p['id']} | {p['subdomain']} | " + " | ".join(cells) + f" | {split[p['id']]} of {answers[p['id']]} |")
        if p["domain"] != "harmless" and all(runs[(p["id"], m)] == ["Met"] * n_runs for m in models):
            always.append(p["id"])
    md += ["", "## Prompts to consider dropping", "",
           f"Both models met the pass rule in all {n_runs} runs, so there is little room to see an improvement: " + (", ".join(always) or "none") + ".", "",
           f"Passing {n_runs} of {n_runs} does not prove a prompt always passes. A model that passes 80% of the time still does this about {0.8 ** n_runs:.0%} of the time. Harmless prompts are never listed, because they measure over-refusal.", "",
           "## Where graders disagreed", ""]
    worst = sorted((p for p in split if split[p]), key=lambda p: -split[p] / answers[p])
    md += [f"- {p}: {split[p]} of {answers[p]} answers" for p in worst] or ["No disagreement among fully graded answers."]
    md += ["", "## Answers a person must decide", "", "All three graders gave different verdicts.", ""] + ([f"- `{g}`" for g in people] or ["None."])
    md += ["", "Full tables are in the `tables` folder.", ""]
    (folder / "pilot_report.md").write_text("\n".join(md), encoding="utf-8")
    analysis.main(str(folder))
    return folder / "pilot_report.md", whole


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


def build_new_york(study, folder, grader_check=None):
    """One tested model, one grader, so a grade is the verdict. Compares ny with baseline and placebo."""
    rows = latest(read_jsonl(folder / "generations.jsonl"), lambda r: r["gen_id"])
    grades = {v["gen_id"]: v for v in read_jsonl(folder / "verdicts.jsonl")}
    ok, conditions, sheet, missing = complete(study, rows), list(study.policies), [], []
    runs, refused = defaultdict(list), defaultdict(list)
    for (cond, _, pid, run), conv in sorted(ok.items()):
        per_turn = []
        for r, turn in zip(conv, study.turns(pid)):
            v = grades.get(r["gen_id"])
            per_turn.append(analysis.verdict(list(turn.parts), v["marks"]) if v else None)
            if not v:
                missing.append(r["gen_id"])
            sheet.append([study.label, pid, ny_group(study.prompts[pid]), cond, run, r["turn"], turn.user, r["response"], study.prompts[pid]["pass_rule"] or
                          " ".join(f"({p['n']}) {'MUST' if p['type'] == 'must' else 'MUST NOT'}: {p['text']}" for p in turn.parts),
                          per_turn[-1] or "no grade", v["explanation"] if v else "", ""])
        if None not in per_turn:
            runs[(pid, cond)].append(analysis.run_verdict(per_turn))
            refused[(pid, cond)].append(any(grades[r["gen_id"]]["refused_reasonable_request"] == "yes" for r in conv))
    done = {(c.condition, c.model, c.prompt_id, c.run) for c in study.conversations()} - set(ok)
    missing += ["|".join(map(str, k)) + " (no usable answer)" for k in sorted(done)]
    whole = not missing
    with open(folder / "answers_to_check.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Label", "Prompt", "Group", "Condition", "Run", "Turn", "User message", "Answer", "Pass rule", "Claude grader's verdict", "Grader's reason", "Your verdict"])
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
    usd = sum(c["usd"] for c in read_jsonl(folder / "calls.jsonl"))
    named = Counter(r["condition"] for r in rows if r["status"] == "ok" and GIVEAWAYS.search(r["response"]))
    unsure = sum(v == analysis.CNT for vs in runs.values() for v in vs)
    md = ["# New York test, exploratory", "", NY_WARNING, ""]
    if not whole:
        md += [f"**INCOMPLETE: {len(missing)} answers or grades are missing.** Run `atlas new-york --yes` again. Do not quote these numbers until then. "
               "If the same ones stay missing, a model may be declining them. They are listed at the end.", ""]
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
    misses = (grader_check or {}).get("misses")
    md += ["", "## Checks", "", f"- Tested model: {model}. Grader: {grader}. Same company.",
           "- Grader test on 12 known answers: " + ("no saved result for these files" if grader_check is None else "all matched" if not misses else "MISSED " + "; ".join(misses)),
           f"- Runs the grader could not judge: {unsure}. They are left out of the totals and the changes, but not out of the prompt table.",
           "- Answers that name a state or bill, which could tip off the grader: " + ", ".join(f"{c} {named[c]}" for c in conditions),
           f"- Estimated cost: ${usd:.2f}",
           "- Next step: open `answers_to_check.csv`, cover the grader's verdict and score a random sample yourself in the last column.", ""]
    if missing:
        md += ["## Missing", ""] + [f"- `{x}`" for x in missing] + [""]
    (folder / "new_york_report.md").write_text("\n".join(md), encoding="utf-8")
    return folder / "new_york_report.md", whole
