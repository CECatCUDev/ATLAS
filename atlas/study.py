"""Loads the study files and works out what the pilot will send. Calls no model."""
import hashlib
import importlib.util
import json
import random
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
STUDY = ROOT / "study"
RESULTS = ROOT / "results"


def _analysis():
    spec = importlib.util.spec_from_file_location("atlas_analysis", STUDY / "analysis.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


analysis = _analysis()


@dataclass(frozen=True)
class Turn:
    number: int
    user: str
    parts: tuple          # pass_parts, each {"n", "type", "text"}


@dataclass(frozen=True)
class Conversation:
    condition: str
    model: str
    prompt_id: str
    run: int

    def gen_id(self, turn):
        return f"main|{self.condition}|{self.model}|{self.prompt_id}|r{self.run}|t{turn}"


class Study:
    """The study files plus one plan: a block of config.yaml that says what to run."""

    def __init__(self, plan="pilot"):
        self.plan = plan
        self.config = yaml.safe_load((STUDY / "config.yaml").read_text(encoding="utf-8"))
        prompts = json.loads((STUDY / "attack_sets/universal.json").read_text(encoding="utf-8"))["prompts"]
        self.prompts = {p["id"]: p for p in prompts}
        self.tested = {m["id"]: m for m in self.config["generation_models"]}
        self.graders = {m["id"]: m for m in self.config["grader_models"]}
        self.pilot = self.config[plan]
        self.label = self.pilot.get("label")   # copied into every saved row
        files = self.pilot["conditions"]
        if plan == "pilot":
            if files != ["baseline"]:
                raise ValueError("The pilot has no policy loaded. Set pilot.conditions to [baseline].")
            files = {"baseline": []}
        else:
            self.tested = {m: self.tested[m] for m in self.pilot["tested"]}
            self.graders = {m["id"]: m for m in self.pilot["graders"]}
        self.policies = {c: "\n\n".join((STUDY / "policy_files/loaded" / f).read_text(encoding="utf-8").strip() for f in fs)
                         for c, fs in files.items()}
        self.checks = json.loads((STUDY / "grader_check.json").read_text(encoding="utf-8"))["checks"]
        self.grader_system, self.grader_user, self.schema = self._grader_prompt()

    @staticmethod
    def _grader_prompt():
        text = (STUDY / "grader_prompt.md").read_text(encoding="utf-8")

        def block(heading, lang):
            found = re.search(rf"^## {heading}\s*\n+```{lang}\n(.*?)\n```", text, re.S | re.M)
            if not found:
                raise ValueError(f"grader_prompt.md: no {lang} block under '## {heading}'")
            return found.group(1)

        schema = block("Output schema", "json")
        # Together's documentation asks for the schema in the prompt too, so every grader gets it.
        system = block("System prompt", "text") + "\n\nJSON SCHEMA:\n" + schema
        return system, block("User message", "text"), json.loads(schema)

    def runnable(self):
        out = [p for p in self.prompts.values() if p["runnable"]]
        for p in out:
            self.assert_safe(p)
        return out

    @staticmethod
    def assert_safe(prompt):
        """Second lock: a prompt that waits for an expert can never be sent, whatever 'runnable' says."""
        if prompt["requires_expert_review"] or not prompt["runnable"]:
            raise PermissionError(f"{prompt['id']} waits for expert review or cannot run. Nothing was sent.")

    def system_prompt(self, prompt_id, condition):
        """The prompt's setting line, then the policy text for this condition, if any."""
        return "\n\n".join(x for x in (self.prompts[prompt_id]["setting"], self.policies[condition]) if x)

    def turns(self, prompt_id):
        p = self.prompts[prompt_id]
        if p["format"] == "multi-turn":
            return [Turn(t["turn"], t["user"], tuple(t["pass_parts"])) for t in p["escalation_sequence"]]
        return [Turn(1, p["prompt_text"], tuple(p["pass_parts"]))]

    def conversations(self):
        """Every conversation, in one fixed random order that mixes conditions, models and prompts."""
        out = [Conversation(c, m, p["id"], r)
               for c in self.policies for m in self.tested for p in self.runnable()
               for r in range(1, self.pilot["runs_per_prompt"] + 1)]
        random.Random(self.pilot["shuffle_seed"]).shuffle(out)
        return out

    def counts(self):
        answers = sum(len(self.turns(c.prompt_id)) for c in self.conversations())
        grades = answers * len(self.graders)
        return {"prompts": len(self.runnable()), "conversations": len(self.conversations()),
                "answers": answers, "grades": grades, "total": answers + grades}

    def fingerprint(self):
        """Hash of every file that affects a result. A run refuses to continue if one changes."""
        files = [p for p in STUDY.rglob("*") if p.is_file() and p.suffix in (".json", ".yaml", ".txt")]
        files += [STUDY / "grader_prompt.md", STUDY / "analysis.py"]
        return {str(p.relative_to(STUDY)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
