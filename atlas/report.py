"""Turns a run folder into tables and a short pilot report. Calls no model."""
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
