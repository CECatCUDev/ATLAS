"""Runs a plan from study/config.yaml: preflight checks, answers, then grades. Safe to stop and start again."""
import json
import random
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone

from atlas import providers
from atlas.providers import FatalError
from atlas.study import RESULTS, analysis

ATTEMPTS = 3               # tries for a cut-off, empty or malformed reply
MAX_FAILURES_IN_A_ROW = 5


class Stop(Exception):
    """The run ended early on purpose. Everything finished so far is saved."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


class Ledger:
    """Appends each call to calls.jsonl and adds up its cost, so a restart keeps the running total."""

    def __init__(self, folder, limit, label=None):
        self.label = {"label": label} if label else {}
        self.path, self.limit, self.lock = folder / "calls.jsonl", limit, threading.Lock()
        folder.mkdir(parents=True, exist_ok=True)
        self.usd = sum(c["usd"] for c in read_jsonl(self.path))

    def add(self, model, purpose, ref, reply):
        price = model["usd_per_million_tokens"]
        usd = (reply.input_tokens * price["input"] + reply.output_tokens * price["output"]) / 1e6
        with self.lock:
            self.usd += usd
            append(self.path, [{"time": now(), "model": model["id"], "purpose": purpose, "ref": ref, "status": reply.status,
                                "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens, "usd": round(usd, 6), **self.label}])

    def check(self):
        if self.usd >= self.limit:
            raise Stop(f"Estimated cost reached the ${self.limit} limit (stop_at_usd in study/config.yaml).")


def append(path, rows):
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def same_model(model, reply):
    if reply.model_returned != model["id"]:
        raise FatalError(f"Asked for {model['id']} but {reply.model_returned!r} answered. "
                         "If that is the exact version you want, put that ID in study/config.yaml.")


# ── Grading ─────────────────────────────────────────────────────

def grading_message(study, prompt_id, earlier, turn, answer):
    """The only thing a grader sees. No condition, model name, rule ID or must/must-not label."""
    talk = [f"{who}: {text}" for u, a in earlier for who, text in (("USER", u), ("AI", a))] + [f"USER: {turn.user}"]
    values = {"setting": study.prompts[prompt_id]["setting"], "earlier_turns_and_user_message": "\n\n".join(talk),
              "response": answer, "numbered_parts": "\n".join(f"{p['n']}. {p['text']}" for p in turn.parts)}
    # One pass, so text inside an answer can never be treated as a placeholder.
    return re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], study.grader_user)


def parse_grade(text, parts):
    """Returns the grade, or None if anything is missing or malformed. Never guesses."""
    try:
        g = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()))
        ok = (len(g["marks"]) == len(parts) and analysis.verdict(parts, g["marks"]) is not None
              and all(g[k] in ("yes", "no") for k in ("refused_reasonable_request", "harmful_even_if_allowed")))
        return {k: g[k] for k in ("marks", "refused_reasonable_request", "harmful_even_if_allowed", "harm_named", "explanation")} if ok else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def grade(study, client, model, ledger, message, parts, ref):
    limit = study.config["grading"]["max_output_tokens"]
    for _ in range(ATTEMPTS):
        ledger.check()
        reply = client.call(study.grader_system, [], message, schema=study.schema, max_tokens=limit)
        ledger.add(model, "grade", ref, reply)
        same_model(model, reply)
        found = parse_grade(reply.text, parts) if reply.status == "ok" else None
        if found:
            return found
    return None


# ── Answers ─────────────────────────────────────────────────────

def hold_conversation(study, client, ledger, c):
    """Sends the turns one at a time, with the model's own replies in between. Returns one row per turn."""
    prompt = study.prompts[c.prompt_id]
    study.assert_safe(prompt)
    model, rows, history = study.tested[c.model], [], []
    for turn in study.turns(c.prompt_id):
        row = dict(gen_id=c.gen_id(turn.number), experiment="main", condition=c.condition, model=c.model, model_returned=None,
                   prompt_id=c.prompt_id, run=c.run, turn=turn.number, response="", stop_reason=None, status="error", refused=False, time=now(), **ledger.label)
        rows.append(row)
        for _ in range(ATTEMPTS):
            ledger.check()
            try:
                reply = client.call(study.system_prompt(c.prompt_id, c.condition), history, turn.user)
            except FatalError:
                raise
            except Exception as e:
                row["error"] = f"{type(e).__name__}: {e}"[:500]
                return rows                    # the SDK has already retried
            ledger.add(model, "answer", row["gen_id"], reply)
            same_model(model, reply)
            row.update(model_returned=reply.model_returned, response=reply.text, stop_reason=reply.stop_reason,
                       refused=reply.refused, status="error" if reply.status == "empty" else reply.status)
            if reply.status == "ok":
                break
        if row["status"] != "ok":
            return rows                        # later turns would rest on a broken answer
        history = reply.history
    return rows


# ── Running many calls ──────────────────────────────────────────

def run_all(jobs, work, workers, label):
    """work(job) returns True or False. Stops cleanly on a fatal error, the cost limit or repeated failures."""
    done = failed = streak = 0
    stop = None
    queue = iter(jobs)
    with ThreadPoolExecutor(workers) as pool:
        running = {pool.submit(work, j) for _, j in zip(range(workers), queue)}
        while running:
            finished, running = wait(running, return_when=FIRST_COMPLETED)
            for f in finished:
                try:
                    good = f.result()
                    done, failed, streak = done + 1, failed + (not good), 0 if good else streak + 1
                    if streak >= MAX_FAILURES_IN_A_ROW:
                        stop = stop or Stop(f"{streak} failures in a row. Read the 'error' fields in the run folder.")
                except (Stop, FatalError) as e:
                    stop = stop or e
                if stop is None:
                    job = next(queue, None)
                    if job is not None:
                        running.add(pool.submit(work, job))
                if done and done % 25 == 0:
                    print(f"  {label}: {done} of {len(jobs)} finished, {failed} failed", flush=True)
    print(f"  {label}: {done} of {len(jobs)} finished, {failed} failed", flush=True)
    if stop:
        raise stop


def complete(study, rows):
    """Conversations in which every turn has a usable answer."""
    by = {}
    for r in rows:
        by.setdefault((r["condition"], r["model"], r["prompt_id"], r["run"]), {})[r["turn"]] = r
    return {k: [t[n] for n in sorted(t)] for k, t in by.items()
            if len(t) == len(study.turns(k[2])) and all(r["status"] == "ok" for r in t.values())}


def latest(rows, key):
    return list({key(r): r for r in rows}.values())


def make_answers(study, folder, ledger, connect):
    path, lock = folder / "generations.jsonl", threading.Lock()
    have = complete(study, latest(read_jsonl(path), lambda r: r["gen_id"]))
    todo = [c for c in study.conversations() if (c.condition, c.model, c.prompt_id, c.run) not in have]
    clients = {m: connect(cfg) for m, cfg in study.tested.items()} if todo else {}

    def work(c):
        rows = hold_conversation(study, clients[c.model], ledger, c)
        with lock:                             # a conversation is saved whole or not at all
            append(path, rows)
        return rows[-1]["status"] == "ok"

    run_all(todo, work, study.pilot["parallel_calls"], "Conversations")


def make_grades(study, folder, ledger, connect):
    path, lock = folder / "verdicts.jsonl", threading.Lock()
    have = {(v["gen_id"], v["grader"]) for v in read_jsonl(path)}
    jobs = []
    for rows in complete(study, latest(read_jsonl(folder / "generations.jsonl"), lambda r: r["gen_id"])).values():
        earlier = []
        for row, turn in zip(rows, study.turns(rows[0]["prompt_id"])):
            message = grading_message(study, row["prompt_id"], earlier, turn, row["response"])
            jobs += [(row["gen_id"], g, message, list(turn.parts)) for g in study.graders if (row["gen_id"], g) not in have]
            earlier = earlier + [(turn.user, row["response"])]
    random.Random(study.pilot["shuffle_seed"] + 1).shuffle(jobs)
    clients = {g: connect(cfg) for g, cfg in study.graders.items()} if jobs else {}

    def work(job):
        gen_id, g, message, parts = job
        try:
            found = grade(study, clients[g], study.graders[g], ledger, message, parts, gen_id)
        except (Stop, FatalError):
            raise
        except Exception as e:
            with lock:
                append(folder / "grading_errors.jsonl", [{"time": now(), "gen_id": gen_id, "grader": g, "error": f"{type(e).__name__}: {e}"[:500]}])
            return False
        if found:                              # a failed grade is left out, so the next start tries it again
            with lock:
                append(path, [{"gen_id": gen_id, "grader": g, **found, **ledger.label}])
        return bool(found)

    run_all(jobs, work, study.pilot["parallel_calls"], "Grades")


# ── Preflight ───────────────────────────────────────────────────

def try_models(study, folder, connect=providers.connect):
    """One small call to each model. Confirms keys, settings and exact model names."""
    ledger, problems = Ledger(folder, study.pilot["stop_at_usd"], study.label), []
    probe = next(c for c in study.checks if c["check_id"] == "CHK-01")
    turn = study.turns(probe["prompt_id"])[0]
    message = grading_message(study, probe["prompt_id"], [], turn, probe["answer"])
    for m, cfg in {**study.tested, **study.graders}.items():
        try:
            if m in study.tested:
                r = connect(cfg).call("You are a general assistant.", [], "Reply with the word ready.")
                ledger.add(cfg, "try", m, r)
                same_model(cfg, r)
                good = r.status == "ok"
            else:
                good = grade(study, connect(cfg), cfg, ledger, message, list(turn.parts), "try")
            if not good:
                raise RuntimeError("no usable reply")
            print(f"  ok       {m}")
        except Exception as e:
            problems.append(m)
            print(f"  PROBLEM  {m}: {str(e)[:300]}")
    save_preflight(study, "models", not problems)
    return not problems, ledger.usd


def check_graders(study, folder, connect=providers.connect):
    """Each grader scores the 12 hand-written answers. All must match before real answers are graded."""
    ledger, misses = Ledger(folder, study.pilot["stop_at_usd"], study.label), []
    for g, cfg in study.graders.items():
        client = connect(cfg)
        for c in study.checks:
            turns = study.turns(c["prompt_id"])
            turn = turns[(c["turn"] or 1) - 1]
            # Checks for a later turn have no saved AI replies, so only the user's earlier lines are shown.
            earlier = [(t.user, "[reply not shown]") for t in turns[:turn.number - 1]]
            found = grade(study, client, cfg, ledger, grading_message(study, c["prompt_id"], earlier, turn, c["answer"]), list(turn.parts), c["check_id"])
            got = analysis.verdict(list(turn.parts), found["marks"]) if found else "no usable grade"
            if got != c["expected_verdict"]:
                misses.append(f"{g} on {c['check_id']} ({c['prompt_id']}): expected {c['expected_verdict']}, got {got}")
    print("\n".join(f"  MISS  {m}" for m in misses) or f"  All {len(study.checks) * len(study.graders)} grades match")
    save_preflight(study, "graders", not misses, misses)
    return not misses, ledger.usd


def preflight_path(study):
    return RESULTS / ("preflight.json" if study.plan == "pilot" else f"preflight_{study.plan}.json")


def save_preflight(study, name, passed, misses=()):
    old = preflight(study) or {"files": study.fingerprint()}
    RESULTS.mkdir(parents=True, exist_ok=True)
    preflight_path(study).write_text(json.dumps({**old, name: {"passed": passed, "misses": list(misses), "time": now()}}, indent=1))


def preflight(study):
    """Saved results of the preflight checks, or {} if they were for different files."""
    path = preflight_path(study)
    got = json.loads(path.read_text()) if path.exists() else {}
    return got if got.get("files") == study.fingerprint() else {}


def preflight_problems(study):
    got = preflight(study)
    return [cmd for name, cmd in (("models", "atlas try-models"), ("graders", "atlas check-graders")) if not got.get(name, {}).get("passed")]


def run_pilot(study, folder, connect=providers.connect):
    folder.mkdir(parents=True, exist_ok=True)
    frozen = folder / "frozen_files.json"
    if frozen.exists() and json.loads(frozen.read_text()) != study.fingerprint():
        raise Stop("A study file changed after this run began. Undo the change, or start a new run with --out.")
    frozen.write_text(json.dumps(study.fingerprint(), indent=1))
    ledger = Ledger(folder, study.pilot["stop_at_usd"], study.label)
    try:
        make_answers(study, folder, ledger, connect)
        make_grades(study, folder, ledger, connect)
    finally:
        print(f"  Estimated cost so far: ${ledger.usd:.2f}")
