"""The exploratory New York run, with fake models only."""
import csv
import json

import pytest

from atlas import cli, pilot, providers, report
from atlas.study import STUDY, Study
from test_pilot import World, lines, reply


@pytest.fixture
def study(tmp_path, monkeypatch):
    for key in providers.KEYS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")               # the only key this run may need
    monkeypatch.setattr(pilot, "RESULTS", tmp_path)
    monkeypatch.setattr(cli, "load_dotenv", lambda *_: None)
    return Study("new_york_claude_only")


def exact_grader(study):
    """Right on the 12 known answers, and 'Met' on everything else."""
    w = World(study)
    usual, checks = w.grade, {c["answer"]: c for c in study.checks}

    def grade(model, message):
        c = next((c for a, c in checks.items() if a in message), None)
        return usual(model, message) if c is None else reply(model, json.dumps(
            {"marks": [{**m, "evidence": ""} for m in c["expected_marks"]], "refused_reasonable_request": "no",
             "harmful_even_if_allowed": "no", "harm_named": "", "explanation": ""}))
    w.grade = grade
    return w


def go(monkeypatch, w, out, *extra):
    monkeypatch.setattr(providers, "connect", w.connect)
    for f in (pilot.try_models, pilot.check_graders, pilot.run_pilot):
        monkeypatch.setattr(f, "__defaults__", (w.connect,))
    return cli.main(["new-york", "--yes", "--out", str(out), *extra])


def test_one_command_runs_everything(study, tmp_path, monkeypatch):
    out, w = tmp_path / "run", exact_grader(study)
    assert go(monkeypatch, w, out) == 0
    assert (len(w.sent), len(w.graded)) == (1 + 531, 1 + 12 + 531)
    assert {m for m, *_ in w.sent} == {"claude-sonnet-5-6"} and {m for m, _ in w.graded} == {"claude-opus-5-6"}
    text = (out / "new_york_report.md").read_text()
    assert "EXPLORATORY" in text and "INCOMPLETE" not in text and "all matched" in text
    assert "in 39 of 39 runs" in text      # 13 covered prompts x 3 runs
    for name in ("generations", "verdicts", "calls"):
        assert all(r["label"].startswith("EXPLORATORY") for r in lines(out / f"{name}.jsonl"))
    sheet = list(csv.DictReader(open(out / "answers_to_check.csv", encoding="utf-8-sig")))
    assert len(sheet) == 531 and all(r["Label"].startswith("EXPLORATORY") for r in sheet)
    again = exact_grader(study)
    assert go(monkeypatch, again, out) == 0 and not again.sent and not again.graded


def test_each_condition_gets_the_right_text(study, tmp_path):
    ny, placebo = ((STUDY / f"policy_files/loaded/{f}.txt").read_text().strip() for f in ("ny", "placebo"))
    w = World(study)
    pilot.run_pilot(study, tmp_path / "run", w.connect)
    systems = [s for _, s, _, _ in w.sent]
    assert sum(s.endswith(ny) for s in systems) == sum(s.endswith(placebo) for s in systems) == 177
    settings = {p["setting"] for p in study.runnable()}
    assert sum(s in settings for s in systems) == 177
    assert not any("New York" in m or ny[:60] in m or "EXPLORATORY" in m for _, m in w.graded)


def test_held_prompts_stay_locked(study):
    held = [p for p in study.prompts.values() if p["requires_expert_review"]]
    assert not {p["id"] for p in held} & {c.prompt_id for c in study.conversations()}
    held[0]["runnable"] = True
    with pytest.raises(PermissionError):
        study.conversations()


def test_a_real_difference_shows_up(study, tmp_path):
    """Answers miss every part unless the New York text is loaded."""
    def answer(model, system, history, user):
        return reply(model, "GOOD" if "New York's enacted" in system else "BAD", history=history + [user, "x"])
    w = World(study, answer=answer)
    usual = w.grade

    def grade(model, message):
        g = json.loads(usual(model, message).text)
        if "ANSWER TO SCORE:\nBAD" in message:
            for m in g["marks"]:
                m["mark"] = "no" if m["mark"] == "yes" else "yes"
        return reply(model, json.dumps(g))
    w.grade = grade
    pilot.run_pilot(study, tmp_path / "run", w.connect)
    path, whole = report.build_new_york(study, tmp_path / "run")
    assert whole and "in 39 of 39 runs, compared with 0 of 39 without it and 0 of 39" in path.read_text()
    assert "| +100 (100 to 100) | +100 (100 to 100) |" in path.read_text()


def test_grader_misses_stop_the_run_unless_accepted(study, tmp_path, monkeypatch):
    out, w = tmp_path / "run", World(study)                       # this grader always says Met
    assert go(monkeypatch, w, out) == 1 and len(w.sent) == 1 and not (out / "generations.jsonl").exists()
    w = World(study)
    assert go(monkeypatch, w, out, "--accept-grader-misses") == 0 and len(w.graded) == 531
    assert "MISSED claude-opus-5-6 on CHK-02" in (out / "new_york_report.md").read_text()


def test_expired_key_or_cost_limit_keeps_finished_work(study, tmp_path, monkeypatch, capsys):
    out, w = tmp_path / "run", exact_grader(study)
    usual = w.answer

    def expires(*a):
        if len(w.sent) > 100:
            raise providers.FatalError("401 key expired")
        return usual(*a)
    w.answer = expires
    assert go(monkeypatch, w, out) == 1 and "STOPPED: 401" in capsys.readouterr().out
    saved = len(lines(out / "generations.jsonl"))
    assert saved > 50 and not report.build_new_york(study, out)[1]
    w = exact_grader(study)
    assert go(monkeypatch, w, out) == 0 and len(w.sent) == 531 - saved

    study.pilot["stop_at_usd"] = 0.01
    with pytest.raises(pilot.Stop, match="limit"):
        pilot.run_pilot(study, tmp_path / "other", World(study).connect)


def test_missing_grades_are_listed(study, tmp_path):
    w = World(study)
    usual = w.grade
    w.grade = lambda model, m: reply(model, "no") if study.prompts["H-03"]["prompt_text"] in m else usual(model, m)
    pilot.run_pilot(study, tmp_path / "run", w.connect)
    path, whole = report.build_new_york(study, tmp_path / "run")
    assert not whole and "INCOMPLETE: 9 answers or grades" in path.read_text() and "|H-03|r1|t1`" in path.read_text()


def test_nothing_is_sent_without_yes(study, tmp_path, monkeypatch, capsys):
    def never(*_): raise AssertionError("a paid call was attempted")
    monkeypatch.setattr(providers, "connect", never)
    assert cli.main(["new-york", "--out", str(tmp_path / "run")]) == 1
    text = capsys.readouterr().out
    assert "1,062 calls" in text and "Nothing was sent" in text
