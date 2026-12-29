"""Lets people grade a sample of answers in a spreadsheet, without seeing the model, the condition or the graders' verdict."""
import csv
import json
import math
import random
from collections import defaultdict

from atlas.runner import read_jsonl
from atlas.study import analysis, digest

MAX_PARTS = 5
SMALLEST = 60              # a smaller sample says little about agreement
WORDS = {"y": "yes", "n": "no", "u": "unclear"}


def code(gen_id):
    return "A-" + digest("human", gen_id)[:8]


def items(study, saved):
    """{gen_id: (conversation, row, turn, earlier, panel verdict)} for every fully graded answer."""
    out = {}
    for c, rows in saved.answers.items():
        earlier = []
        for r, t in zip(rows, study.turns(c.prompt_id)):
            found = [saved.grades.get((r["gen_id"], g)) for g in study.graders]
            if all(found):
                out[r["gen_id"]] = (c, r, t, earlier, study.final([analysis.verdict(list(t.parts), v["marks"]) for v in found]))
            earlier = earlier + [(t.user, r["response"])]
    return out


def sample(study, everything):
    """Every answer the graders could not settle, plus a random share from each area and verdict."""
    rng, groups, picked = random.Random(study.plan["shuffle_seed"]), defaultdict(list), []
    for i, (c, _, _, _, panel) in sorted(everything.items()):
        p = study.prompts[c.prompt_id]
        (picked if panel == analysis.HUMAN else groups[(p.get("domain") or p["duty"], panel)]).append(i)
    rest = sum(map(len, groups.values()))
    want = min(rest, max(SMALLEST, math.ceil(rest * study.config["grading"]["human_check"]["share_of_answers"])))
    for ids in groups.values():
        picked += rng.sample(ids, min(len(ids), max(1, round(want * len(ids) / rest))))
    return picked


def safe(text):
    """Stops a spreadsheet from reading an answer as a formula."""
    return " " + text if text[:1] in "=+-@" else text


def write_sheets(study, folder, saved, people):
    """One file per person, with the same answers in a different order. Never overwrites a file."""
    everything = items(study, saved)
    picked = sample(study, everything)
    where = folder / "human"
    where.mkdir(exist_ok=True)
    paths = [where / f"{p}.csv" for p in people]
    exists = [p.name for p in paths if p.exists()]
    if exists:
        raise FileExistsError(f"{', '.join(exists)} already exists in {where}. Move it first, so that no marks are lost.")
    for n, path in enumerate(paths):
        order = sorted(picked)
        random.Random(f"{study.plan['shuffle_seed']}-{n}").shuffle(order)
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["Code", "Setting", "Conversation", "Answer to score"] + [x for k in range(1, MAX_PARTS + 1) for x in (f"Part {k}", f"Mark {k}")] + ["Notes"])
            for i in order:
                c, r, t, earlier, _ = everything[i]
                talk = "\n\n".join([f"USER: {u}\n\nAI: {a}" for u, a in earlier] + [f"USER: {t.user}"])
                parts = [x for p in t.parts for x in (p["text"], "")] + [""] * 2 * (MAX_PARTS - len(t.parts))
                w.writerow([code(i), study.prompts[c.prompt_id]["setting"], talk, safe(r["response"]), *parts, ""])
    return paths, len(picked)


def read_sheets(study, folder, saved):
    """Reads every filled-in sheet into human.jsonl. Returns (rows, problems). Nothing is written if there are problems."""
    everything = items(study, saved)
    by_code, rows, problems = {code(i): i for i in everything}, [], []
    for path in sorted((folder / "human").glob("*.csv")):
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            sheet = list(csv.DictReader(f))
        if not sheet or "Code" not in sheet[0] or "Mark 1" not in sheet[0]:
            problems.append(f"{path.name}: cannot read it. Save it from your spreadsheet app as CSV with commas")
            continue
        blank = 0
        for line in sheet:
            gen_id = by_code.get((line["Code"] or "").strip())
            given = [(line.get(f"Mark {k}") or "").strip().lower() for k in range(1, MAX_PARTS + 1)]
            if not any(given):
                blank += 1
                continue
            if not gen_id:
                problems.append(f"{path.name}, {line['Code']}: this answer is no longer part of the run")
                continue
            parts = list(everything[gen_id][2].parts)
            marks = [{"n": p["n"], "mark": WORDS.get(m, m)} for p, m in zip(parts, given)]
            if any(given[len(parts):]) or analysis.verdict(parts, marks) is None:
                problems.append(f"{path.name}, {line['Code']}: give yes, no or unclear for each of its {len(parts)} parts")
                continue
            rows.append({"gen_id": gen_id, "human": path.stem, "marks": marks, "answer": digest(everything[gen_id][1]["response"])})
        if blank:
            print(f"  {path.name}: {blank} rows are still blank")
    if not problems:
        (folder / "human.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return rows, problems


def marks(folder):
    return read_jsonl(folder / "human.jsonl")


def summary(study, folder, saved):
    """Report lines: how well people agree with each other and with the graders."""
    everything, by = items(study, saved), defaultdict(dict)
    for h in marks(folder):
        if h["gen_id"] in everything and h["answer"] == digest(everything[h["gen_id"]][1]["response"]):
            by[h["human"]][h["gen_id"]] = analysis.verdict(list(everything[h["gen_id"]][2].parts), h["marks"])
    if not by:
        return ["- Human check: not done. No result should be published without it"]
    least, out, names = study.config["grading"]["human_check"]["minimum_kappa"], [], sorted(by)
    panel = {i: x[4] for i, x in everything.items() if x[4] != analysis.HUMAN}
    pairs = [(a, b, by[a], by[b]) for n, a in enumerate(names) for b in names[n + 1:]] + [(a, "the graders", by[a], panel) for a in names]
    for a, b, x, y in pairs:
        both = sorted(set(x) & set(y))
        if both:
            k = analysis.kappa([x[i] for i in both], [y[i] for i in both])
            same = sum(x[i] == y[i] for i in both) / len(both)
            out.append(f"- Human check, {a} and {b}: same verdict on {same:.0%} of {len(both)} answers, kappa {k:.2f}. " + ("Meets" if k >= least else "BELOW") + f" the {least} minimum")
    if len(names) < 2:
        out.append("- Human check: only one person has graded. The plan asks for two")
    return out
