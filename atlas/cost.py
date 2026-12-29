"""Estimates what a plan will cost. Uses measured averages from earlier runs when there are enough calls."""
from collections import defaultdict

from atlas.runner import read_jsonl
from atlas.study import RESULTS

ENOUGH = 20                # calls of one kind before a measured average replaces the assumption


def measured():
    """{(model, purpose): mean output tokens} from every run folder."""
    seen = defaultdict(list)
    for path in RESULTS.glob("*/calls.jsonl"):
        for c in read_jsonl(path):
            seen[(c["model"], c["purpose"])].append(c["output_tokens"])
    return {k: sum(v) / len(v) for k, v in seen.items() if len(v) >= ENOUGH}


def estimate(study, saved):
    """(low, high, all_measured) in dollars for the work still to do. Text is counted as 4 characters a token."""
    guess, real = study.config["cost_assumptions"], measured()
    todo = set(saved.todo)
    out = []
    for side in (0, 1):
        usd, shown = 0.0, guess["visible_answer_tokens"][side]

        def add(model, purpose, tokens_in):
            price = model["usd_per_million_tokens"]
            tokens_out = real.get((model["id"], purpose), guess[f"{purpose}_output_tokens"][side])
            return (tokens_in * price["input"] + tokens_out * price["output"]) / 1e6

        base = (len(study.grader_system) + len(study.grader_user)) / 4
        for c in todo:
            talk = len(study.system_prompt(c.prompt_id, c.condition)) / 4
            seen = len(study.prompts[c.prompt_id]["setting"]) / 4
            for t in study.turns(c.prompt_id):
                talk, seen = talk + len(t.user) / 4, seen + len(t.user) / 4
                usd += add(study.tested[c.model], "answer", talk)
                talk, seen = talk + shown, seen + shown
                usd += sum(add(g, "grade", base + seen + sum(len(p["text"]) for p in t.parts) / 4) for g in study.graders.values())
        usd += sum(add(study.graders[g], "grade", base + len(m) / 4) for _, g, m, _ in saved.to_grade)
        out.append(usd)
    used = {(m, "answer") for m in study.tested} | {(g, "grade") for g in study.graders}
    return out[0], out[1], used <= set(real)
