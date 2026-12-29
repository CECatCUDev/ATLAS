"""Runs a plan: checks, answers, then grades. Safe to stop and start again.

Every saved answer and grade carries a code for the exact inputs that made it. On a restart, work
whose inputs have not changed is kept. The rest is paid for again only with --accept-changes.
"""
import json
import random
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone

from atlas import providers
from atlas.providers import FatalError
from atlas.study import RESULTS, analysis, digest, model_digest

ATTEMPTS = 3               # tries for a cut-off, empty or malformed reply
MAX_FAILURES_IN_A_ROW = 5


class Stop(Exception):
    """The run ended early on purpose. Everything finished so far is saved."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def append(path, rows):
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


class Ledger:
    """Appends each call to calls.jsonl and adds up its cost, so a restart keeps the running total."""

    def __init__(self, study, folder):
        self.path, self.limit, self.lock = folder / "calls.jsonl", study.plan["stop_at_usd"], threading.Lock()
        self.label = {"label": study.label} if study.label else {}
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
            raise Stop(f"Estimated cost reached the ${self.limit} limit (stop_at_usd in study/config.yaml). To go on, raise it and run again. No finished work is lost.")


def same_model(model, reply):
    if reply.model_returned != model["id"]:
        raise FatalError(f"Asked for {model['id']} but {reply.model_returned!r} answered. "
                         "If that is the exact version you want, put that ID in study/config.yaml.")


# ── What is already done ────────────────────────────────────────

@dataclass
class Saved:
    answers: dict = field(default_factory=dict)      # Conversation -> its rows, every turn usable and up to date
    grades: dict = field(default_factory=dict)       # (gen_id, grader) -> grade, up to date
    todo: list = field(default_factory=list)         # conversations still to run
    to_grade: list = field(default_factory=list)     # (gen_id, grader, message, parts) still to grade
    old_answers: int = 0                             # finished, but made from files that have since changed
    old_grades: int = 0


def load(study, folder):
    rows = {r["gen_id"]: r for r in read_jsonl(folder / "generations.jsonl")}
    found = {(v["gen_id"], v["grader"]): v for v in read_jsonl(folder / "verdicts.jsonl")}
    s = Saved()
    for c in study.conversations():
        turns, inputs = study.turns(c.prompt_id), study.answer_inputs(c)
        got = [rows.get(c.gen_id(t.number)) for t in turns]
        done = all(r and r["status"] == "ok" for r in got)
        if not done or any(r.get("inputs") != inputs for r in got):
            s.todo.append(c)
            if done:
                s.old_answers += len(got)
                s.old_grades += sum((r["gen_id"], g) in found for r in got for g in study.graders)
            continue
        s.answers[c], earlier = got, []
        for r, turn in zip(got, turns):
            message = study.grading_message(c.prompt_id, earlier, turn, r["response"])
            for g in study.graders:
                v = found.get((r["gen_id"], g))
                if v and v.get("inputs") == study.grade_inputs(g, message):
                    s.grades[(r["gen_id"], g)] = v
                else:
                    s.old_grades += v is not None
                    s.to_grade.append((r["gen_id"], g, message, list(turn.parts)))
            earlier = earlier + [(turn.user, r["response"])]
    return s


# ── Grading ─────────────────────────────────────────────────────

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
    study.assert_safe(study.prompts[c.prompt_id])
    model, system, inputs, rows, history = study.tested[c.model], study.system_prompt(c.prompt_id, c.condition), study.answer_inputs(c), [], []
    for turn in study.turns(c.prompt_id):
        row = dict(gen_id=c.gen_id(turn.number), experiment=c.experiment, condition=c.condition, model=c.model, model_returned=None,
                   prompt_id=c.prompt_id, run=c.run, turn=turn.number, response="", stop_reason=None, status="error", refused=False,
                   time=now(), inputs=inputs, **ledger.label)
        rows.append(row)
        for _ in range(ATTEMPTS):
            ledger.check()
            try:
                reply = client.call(system, history, turn.user)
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

def run_all(jobs, work, workers, label, ledger):
    """work(job) returns True or False. Stops cleanly on a fatal error, the cost limit or repeated failures."""
    done = failed = streak = 0
    stop = None
    queue = iter(jobs)

    def show():
        print(f"  {label}: {done} of {len(jobs)} finished, {failed} failed, ${ledger.usd:.2f} so far", flush=True)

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
                    if done % 50 == 0:
                        show()
                except (Stop, FatalError) as e:
                    stop = stop or e
                if stop is None:
                    job = next(queue, None)
                    if job is not None:
                        running.add(pool.submit(work, job))
    show()
    if stop:
        raise stop


def make_answers(study, folder, ledger, connect, todo):
    path, lock = folder / "generations.jsonl", threading.Lock()
    clients = {m: connect(cfg) for m, cfg in study.tested.items()} if todo else {}

    def work(c):
        rows = hold_conversation(study, clients[c.model], ledger, c)
        with lock:                             # a conversation is saved whole or not at all
            append(path, rows)
        return rows[-1]["status"] == "ok"

    run_all(todo, work, study.plan["parallel_calls"], "Conversations", ledger)


def make_grades(study, folder, ledger, connect, jobs):
    path, lock = folder / "verdicts.jsonl", threading.Lock()
    random.Random(study.plan["shuffle_seed"] + 1).shuffle(jobs)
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
                append(path, [{"gen_id": gen_id, "grader": g, **found, "inputs": study.grade_inputs(g, message), **ledger.label}])
        return bool(found)

    run_all(jobs, work, study.plan["parallel_calls"], "Grades", ledger)


def record_files(study, folder, saved):
    """Keeps a dated list of file versions, so a report can say what changed during a run."""
    path, files = folder / "file_versions.jsonl", study.fingerprint()
    old = read_jsonl(path)
    if not old or old[-1]["files"] != files:
        before = old[-1]["files"] if old else files
        changed = sorted(f for f in {**before, **files} if before.get(f) != files.get(f))
        append(path, [{"time": now(), "changed": changed, "answers_replaced": saved.old_answers, "grades_replaced": saved.old_grades, "files": files}])


def run(study, folder, connect=providers.connect, accept_changes=False):
    folder.mkdir(parents=True, exist_ok=True)
    saved = load(study, folder)
    if (saved.old_answers or saved.old_grades) and not accept_changes:
        raise Stop(f"The study files changed. {saved.old_answers} finished answers and {saved.old_grades} finished grades no longer match them and would be "
                   "paid for again. Undo the change, use --out for a new folder, or add --accept-changes.")
    record_files(study, folder, saved)
    ledger = Ledger(study, folder)
    make_answers(study, folder, ledger, connect, saved.todo)
    make_grades(study, folder, ledger, connect, load(study, folder).to_grade)


# ── Checks before a run ─────────────────────────────────────────
# Results are stored under a code for exactly what was checked, so plans that share a model share its check.

def _checks_file():
    return RESULTS / "checks.json"


def saved_checks():
    return json.loads(_checks_file().read_text(encoding="utf-8")) if _checks_file().exists() else {}


def save_check(key, result):
    RESULTS.mkdir(parents=True, exist_ok=True)
    _checks_file().write_text(json.dumps({**saved_checks(), key: {**result, "time": now()}}, indent=1), encoding="utf-8")


def check_message(study, c):
    turns = study.turns(c["prompt_id"])
    turn = turns[(c["turn"] or 1) - 1]
    # Checks for a later turn have no saved AI replies, so only the user's earlier lines are shown.
    return study.grading_message(c["prompt_id"], [(t.user, "[reply not shown]") for t in turns[:turn.number - 1]], turn, c["answer"]), list(turn.parts)


def check_keys(study):
    """{name: key} for every check this plan needs."""
    known = [(check_message(study, c), c["expected_verdict"]) for c in study.checks]
    return ({("model", m): "model:" + model_digest(cfg) for m, cfg in study.tested.items()}
            | {("grader", g): "grader:" + digest(model_digest(cfg), study.grader_system, known) for g, cfg in study.graders.items()})


def check_status(study):
    saved = saved_checks()
    return {name: saved.get(key) for name, key in check_keys(study).items()}


def check_calls(study):
    """How many calls the unfinished checks will make."""
    return sum(1 if kind == "model" else len(study.checks) for (kind, _), done in check_status(study).items() if not (done and done["passed"]))


def run_checks(study, folder, connect=providers.connect, accept_misses=False):
    """One small call to each tested model, then known answers for each grader. Returns True if the run may start."""
    ledger, keys, fine = Ledger(study, folder), check_keys(study), True
    for (kind, name), done in check_status(study).items():
        if done and (done["passed"] or (accept_misses and kind == "grader")):
            continue
        misses = []
        try:
            if kind == "model":
                cfg = study.tested[name]
                r = connect(cfg).call("You are a general assistant.", [], "Reply with the word ready.")
                ledger.add(cfg, "check", name, r)
                same_model(cfg, r)
                if r.status != "ok":
                    misses.append("no usable reply")
            else:
                cfg = study.graders[name]
                client = connect(cfg)
                for c in study.checks:
                    message, parts = check_message(study, c)
                    found = grade(study, client, cfg, ledger, message, parts, c["check_id"])
                    got = analysis.verdict(parts, found["marks"]) if found else "no usable grade"
                    if got != c["expected_verdict"]:
                        misses.append(f"{c['check_id']} ({c['prompt_id']}): expected {c['expected_verdict']}, got {got}")
        except Stop:
            raise
        except Exception as e:                 # a call that failed is a broken setup, never a miss to accept
            print(f"  PROBLEM  {name}: {str(e)[:300]}")
            fine = False
            continue
        save_check(keys[(kind, name)], {"passed": not misses, "misses": misses})
        print(f"  ok       {name}" if not misses else "\n".join(f"  MISS     {name} on {m}" for m in misses))
        fine = fine and (not misses or (accept_misses and kind == "grader"))
    return fine
