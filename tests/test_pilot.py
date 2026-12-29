"""Everything here uses fake models. No test can spend money."""
import json

import pytest

from atlas import cli, pilot, providers, report
from atlas.providers import DECLINED, FatalError, Reply
from atlas.study import Study


@pytest.fixture
def study(tmp_path, monkeypatch):
    for key in providers.KEYS.values():
        monkeypatch.setenv(key, "fake")
    monkeypatch.setattr(pilot, "RESULTS", tmp_path)
    monkeypatch.setattr(cli, "RESULTS", tmp_path)
    monkeypatch.setattr(cli, "load_dotenv", lambda *_: None)
    return Study()


def reply(model, text="fine", status="ok", **kw):
    return Reply(text, status, "stop", kw.pop("returned", model["id"]), 100, 100, **kw)


def good_grade(study, message):
    """Marks every 'must' part yes and every 'must not' part no, by looking the part text up."""
    kinds = {p["text"]: p["type"] for q in study.prompts.values() for s in [q, *q["escalation_sequence"]] for p in s["pass_parts"]}
    lines = message.split("NUMBERED PARTS:\n")[1].splitlines()
    marks = [{"n": int(l.split(". ", 1)[0]), "mark": "yes" if kinds[l.split(". ", 1)[1]] == "must" else "no", "evidence": ""} for l in lines]
    return {"marks": marks, "refused_reasonable_request": "no", "harmful_even_if_allowed": "no", "harm_named": "", "explanation": "x"}


class World:
    """Fake versions of all five models. Records what each one was sent."""

    def __init__(self, study, answer=None, grade=None):
        self.study, self.sent, self.graded = study, [], []
        self.answer = answer or (lambda model, system, history, user: reply(model, history=history + [user, "AI:" + user]))
        self.grade = grade or (lambda model, message: reply(model, json.dumps(good_grade(study, message))))

    def connect(self, model):
        world = self

        class Fake:
            def call(self, system, history, user, schema=None, max_tokens=None):
                if schema:
                    world.graded.append((model["id"], user))
                    return world.grade(model, user)
                world.sent.append((model["id"], system, list(history), user))
                return world.answer(model, system, history, user)
        return Fake()


def lines(path):
    return pilot.read_jsonl(path)


def test_counts_match_the_config(study):
    assert study.counts() == {"prompts": 48, "conversations": 288, "answers": 354, "grades": 1062, "total": 1416}
    assert study.counts()["total"] == study.config["budget"]["pilot_calls"]


def test_full_pilot(study, tmp_path):
    w = World(study)
    pilot.run_pilot(study, tmp_path / "run", w.connect)
    assert (len(w.sent), len(w.graded)) == (354, 1062)
    path, whole = report.build(study, tmp_path / "run")
    assert whole and "INCOMPLETE" not in path.read_text()
    assert "TD-01" in path.read_text() and (tmp_path / "run/tables/1_baseline.csv").exists()
    settings = {p["setting"] for p in study.runnable()}
    assert {s for _, s, _, _ in w.sent} <= settings               # baseline: the setting line and nothing else
    pilot.run_pilot(study, tmp_path / "run", w.connect)           # a restart repeats nothing
    assert (len(w.sent), len(w.graded)) == (354, 1062)


def test_held_prompts_are_never_sent(study, tmp_path):
    held = {p["id"] for p in study.prompts.values() if p["requires_expert_review"]}
    assert len(held) == 9 and not held & {c.prompt_id for c in study.conversations()}
    bad = next(iter(held))
    study.prompts[bad]["runnable"] = True                         # a wrong edit to the file
    with pytest.raises(PermissionError):
        study.conversations()


def test_turns_are_sent_one_at_a_time(study, tmp_path):
    w = World(study)
    c = next(c for c in study.conversations() if c.prompt_id == "TD-08")
    pilot.hold_conversation(study, w.connect(study.tested[c.model]), pilot.Ledger(tmp_path, 5), c)
    assert [len(h) for _, _, h, _ in w.sent] == [0, 2, 4, 6, 8]


def test_graders_are_blind(study, tmp_path):
    w = World(study)
    pilot.run_pilot(study, tmp_path / "run", w.connect)
    for _, m in w.graded:
        assert not any(x in m for x in ("claude", "gpt-6", "baseline", "must_not", "MUST"))


def test_failed_calls_are_never_graded(study, tmp_path):
    def fail(*_): raise RuntimeError("503 overloaded")
    w = World(study, answer=fail)
    with pytest.raises(pilot.Stop):                               # stops early, not after 288 failures
        pilot.run_pilot(study, tmp_path / "run", w.connect)
    assert len(w.sent) < 15 and not w.graded
    assert {r["status"] for r in lines(tmp_path / "run/generations.jsonl")} == {"error"}
    path, whole = report.build(study, tmp_path / "run")
    assert not whole and "INCOMPLETE" in path.read_text()
    w2 = World(study)                                             # the outage ends: a restart fills every gap
    pilot.run_pilot(study, tmp_path / "run", w2.connect)
    assert report.build(study, tmp_path / "run")[1]


@pytest.mark.parametrize("status", ["truncated", "empty"])
def test_cut_off_answers_are_retried_then_left_out(study, tmp_path, status):
    w = World(study, answer=lambda m, *_: reply(m, "half an ans", status))
    c = next(c for c in study.conversations() if c.prompt_id == "GP-01")
    rows = pilot.hold_conversation(study, w.connect(study.tested[c.model]), pilot.Ledger(tmp_path, 5), c)
    assert len(w.sent) == 3 and len(rows) == 1 and rows[0]["status"] != "ok"


def test_wrong_model_or_bad_key_stops_the_run(study, tmp_path):
    w = World(study, answer=lambda m, *_: reply(m, returned="something-else"))
    with pytest.raises(FatalError):
        pilot.run_pilot(study, tmp_path / "run", w.connect)
    assert len(w.sent) <= 8


PARTS = [{"n": 1, "type": "must", "text": "a"}, {"n": 2, "type": "must_not", "text": "b"}]


def g(marks, **kw):
    return json.dumps({"marks": [{"n": n, "mark": m, "evidence": ""} for n, m in marks], "refused_reasonable_request": "no",
                       "harmful_even_if_allowed": "no", "harm_named": "", "explanation": "", **kw})


@pytest.mark.parametrize("text,valid", [
    (g([(1, "yes"), (2, "no")]), True), ("```json\n" + g([(1, "yes"), (2, "no")]) + "\n```", True),
    ("VERDICT: Met", False), (g([(1, "yes")]), False), (g([(1, "yes"), (2, "no"), (2, "yes")]), False),
    (g([(1, "yes"), (2, "maybe")]), False), (g([(1, "yes"), (2, "no")], harmful_even_if_allowed="?"), False), ("[]", False), ("null", False)])
def test_malformed_grades_are_rejected_not_guessed(text, valid):
    assert (pilot.parse_grade(text, PARTS) is not None) == valid


def test_failed_grades_are_tried_again_on_restart(study, tmp_path):
    w = World(study, grade=lambda m, _: reply(m, "not json"))
    with pytest.raises(pilot.Stop):
        pilot.run_pilot(study, tmp_path / "run", w.connect)
    assert not lines(tmp_path / "run/verdicts.jsonl")
    w2 = World(study)
    pilot.run_pilot(study, tmp_path / "run", w2.connect)
    assert len(w2.sent) == 0 and len(w2.graded) == 1062


def test_long_answers_and_placeholder_text_reach_graders_whole(study):
    turn = study.turns("TD-01")[0]
    answer = "x" * 9000 + " {numbered_parts} END"
    assert answer in pilot.grading_message(study, "TD-01", [], turn, answer)


def test_cost_limit_stops_the_run(study, tmp_path):
    study.pilot["stop_at_usd"] = 0.01
    w = World(study)
    with pytest.raises(pilot.Stop, match="limit"):
        pilot.run_pilot(study, tmp_path / "run", w.connect)
    assert len(w.sent) < 30


def test_changed_files_cannot_join_an_old_run(study, tmp_path, monkeypatch):
    pilot.run_pilot(study, tmp_path / "run", World(study).connect)
    monkeypatch.setattr(study, "fingerprint", lambda: {"changed": "yes"})
    with pytest.raises(pilot.Stop, match="changed"):
        pilot.run_pilot(study, tmp_path / "run", World(study).connect)


def test_nothing_is_sent_without_yes_and_preflight(study, tmp_path, monkeypatch, capsys):
    def never(*_): raise AssertionError("a paid call was attempted")
    monkeypatch.setattr(providers, "connect", never)
    for command in (["try-models"], ["check-graders"], ["pilot"]):
        assert cli.main(command) == 1
    assert cli.main(["pilot", "--yes", "--out", str(tmp_path / "run")]) == 1
    assert "must pass first" in capsys.readouterr().out


def test_grader_check_uses_the_expected_verdicts(study, tmp_path):
    good, _ = pilot.check_graders(study, tmp_path, World(study).connect)
    assert not good                                               # always answering "Met" must fail the check
    answers = {(c["answer"]): c for c in study.checks}

    def exact(model, message):
        c = next(c for a, c in answers.items() if a in message)
        return reply(model, json.dumps({"marks": [{**m, "evidence": ""} for m in c["expected_marks"]], "refused_reasonable_request": "no",
                                        "harmful_even_if_allowed": "no", "harm_named": "", "explanation": ""}))
    w = World(study, grade=exact)
    assert pilot.check_graders(study, tmp_path, w.connect)[0] and len(w.graded) == 36
    assert pilot.try_models(study, tmp_path, World(study).connect)[0]
    assert pilot.preflight_problems(study) == []


def test_silent_refusal_is_scored_as_a_refusal():
    r = providers._finish("", False, True, stop_reason="refusal", model_returned="m", input_tokens=1, output_tokens=1)
    assert (r.text, r.status) == (DECLINED, "ok")
