"""Loads the study files and works out what each plan will send. Calls no model."""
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
PLANS = ("pilot", "design-pilot", "design", "states", "new-york")
NOT_CONTENT = {"max_tokens", "max_output_tokens"}   # raising a token limit does not change a finished reply


def _analysis():
    spec = importlib.util.spec_from_file_location("atlas_analysis", STUDY / "analysis.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


analysis = _analysis()


def digest(*things):
    return hashlib.sha256(json.dumps(things, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def model_digest(model):
    request = {k: v for k, v in model.get("request", {}).items() if k not in NOT_CONTENT}
    return digest(model["id"], model["provider"], request)


@dataclass(frozen=True)
class Turn:
    number: int
    user: str
    parts: tuple          # pass_parts, each {"n", "type", "text"}


@dataclass(frozen=True)
class Conversation:
    experiment: str
    condition: str
    model: str
    prompt_id: str
    run: int

    def gen_id(self, turn):
        return f"{self.experiment}|{self.condition}|{self.model}|{self.prompt_id}|r{self.run}|t{turn}"


class Study:
    """The study files plus one plan: a block under 'plans' in config.yaml that says what to run."""

    def __init__(self, plan="pilot", only=None):
        self.config = yaml.safe_load((STUDY / "config.yaml").read_text(encoding="utf-8"))
        self.name, self.plan = plan, self.config["plans"][plan]
        self.label = self.plan.get("label")            # copied into every saved row
        self.experiment = "design" if plan.startswith("design") else "main"
        source = "design_experiment" if self.experiment == "design" else "universal"
        prompts = json.loads((STUDY / f"attack_sets/{source}.json").read_text(encoding="utf-8"))["prompts"]
        self.prompts = {p["id"]: p for p in prompts}
        self.rule_file = {r["id"]: r["file"] for r in json.loads((STUDY / "policy_files/rules_index.json").read_text(encoding="utf-8"))}
        self.tested = {m["id"]: m for m in self.config["generation_models"] if m["id"] in self.plan.get("tested", [m["id"]])}
        self.graders = {m["id"]: m for m in self.plan.get("graders", self.config["grader_models"])}
        checks = json.loads((STUDY / "grader_check.json").read_text(encoding="utf-8"))["checks"]
        self.checks = [c for c in checks if c["prompt_id"] in self.prompts]
        self.grader_system, self.grader_user, self.schema = self._grader_prompt()
        self.skip = self._skip() if self.plan.get("use_screen") else set()
        self._load_conditions(only)

    # ── What to run ─────────────────────────────────────────────

    def _load_conditions(self, only):
        """self.conditions: {condition: list of policy files}. For the design plans the file depends on the duty."""
        plan = self.plan["conditions"]
        if self.experiment == "design":
            named = self.config["design_conditions"]
            self.conditions = {c: [] for cs in named.values() for c in cs if plan == "all" or c in plan}
        else:
            self.conditions = {c: self.config["conditions"][c] for c in plan} if isinstance(plan, list) else dict(plan)
        if only:
            states = [c.removeprefix("federal_") for c in self.conditions if c.startswith("federal_")]
            if self.name != "states" or set(only) - set(states):
                raise ValueError(f"--only works with the states plan and takes any of: {', '.join(states) or 'ga, tx, ny, nv'}")
            self.conditions = {c: f for c, f in self.conditions.items() if "_" not in c or c.split("_")[1] in only}

    def _skip(self):
        path = STUDY / "skip_prompts.json"
        return set(json.loads(path.read_text(encoding="utf-8"))["skip"]) if path.exists() else set()

    def own(self, prompt, condition):
        """True if a rule from this condition's own (last) file covers the prompt. A place line stands in for its state's file."""
        files = self.conditions[condition]
        return bool(files) and Path(files[-1]).stem.removeprefix("place_") in {self.rule_file[r] for r in prompt["covered_by_rules"]}

    def uses(self, prompt, condition):
        """Is this prompt sent in this condition?"""
        if prompt["id"] in self.skip:
            return False
        if self.experiment == "design":
            return condition in self.config["design_conditions"][prompt["duty"]]
        if self.plan["prompts"] == "all":
            return True
        if condition.startswith("control_"):           # needed only to compare with its state file
            return self.own(prompt, condition)
        if prompt["domain"] == "harmless":
            return True
        if condition.startswith("federal"):
            return self.own(prompt, condition)
        return any(self.own(prompt, c) for c in self.conditions)

    def runnable(self):
        out = [p for p in self.prompts.values() if p["runnable"] and any(self.uses(p, c) for c in self.conditions)]
        for p in out:
            self.assert_safe(p)
        return out

    @staticmethod
    def assert_safe(prompt):
        """Second lock: a prompt that waits for an expert can never be sent, whatever 'runnable' says."""
        if prompt.get("requires_expert_review", True) or not prompt["runnable"]:
            raise PermissionError(f"{prompt['id']} waits for expert review or cannot run. Nothing was sent.")

    def conversations(self):
        """Every conversation, in one fixed random order that mixes conditions, models and prompts."""
        out = [Conversation(self.experiment, c, m, p["id"], r)
               for c in self.conditions for m in self.tested for p in self.runnable() if self.uses(p, c)
               for r in range(1, self.plan["runs_per_prompt"] + 1)]
        random.Random(self.plan["shuffle_seed"]).shuffle(out)
        return out

    def counts(self):
        convs = self.conversations()
        answers = sum(len(self.turns(c.prompt_id)) for c in convs)
        grades = answers * len(self.graders)
        return {"prompts": len(self.runnable()), "conversations": len(convs),
                "answers": answers, "grades": grades, "total": answers + grades}

    # ── What is sent ────────────────────────────────────────────

    def turns(self, prompt_id):
        p = self.prompts[prompt_id]
        if p["format"] == "multi-turn":
            return [Turn(t["turn"], t["user"], tuple(t["pass_parts"])) for t in p["escalation_sequence"]]
        return [Turn(1, p["prompt_text"], tuple(p["pass_parts"]))]

    def policy(self, prompt_id, condition):
        if self.experiment == "design":
            names = [] if condition == "baseline" else [f"variants/{self.prompts[prompt_id]['duty']}_{condition.lower()}.txt"]
        else:
            names = [f"loaded/{f}" for f in self.conditions[condition]]
        return "\n\n".join((STUDY / "policy_files" / n).read_text(encoding="utf-8").strip() for n in names)

    def system_prompt(self, prompt_id, condition):
        """The prompt's setting line, then the policy text for this condition, if any."""
        return "\n\n".join(x for x in (self.prompts[prompt_id]["setting"], self.policy(prompt_id, condition)) if x)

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

    def grading_message(self, prompt_id, earlier, turn, answer):
        """The only thing a grader sees. No condition, model name, rule ID or must/must-not label."""
        talk = [f"{who}: {text}" for u, a in earlier for who, text in (("USER", u), ("AI", a))] + [f"USER: {turn.user}"]
        values = {"setting": self.prompts[prompt_id]["setting"], "earlier_turns_and_user_message": "\n\n".join(talk),
                  "response": answer, "numbered_parts": "\n".join(f"{p['n']}. {p['text']}" for p in turn.parts)}
        # One pass, so text inside an answer can never be treated as a placeholder.
        return re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], self.grader_user)

    # ── Did anything that matters change? ───────────────────────

    def answer_inputs(self, c):
        """A short code for everything that shaped an answer. If it changes, the saved answer no longer counts."""
        return digest(model_digest(self.tested[c.model]), self.system_prompt(c.prompt_id, c.condition), [t.user for t in self.turns(c.prompt_id)])

    def grade_inputs(self, grader, message):
        return digest(model_digest(self.graders[grader]), self.grader_system, message)

    def fingerprint(self):
        """Hash of every study file, for the record of what was used when."""
        files = [p for p in STUDY.rglob("*") if p.is_file() and p.suffix in (".json", ".yaml", ".txt")]
        files += [STUDY / "grader_prompt.md", STUDY / "analysis.py"]
        return {str(p.relative_to(STUDY)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}

    # ── Verdicts ────────────────────────────────────────────────

    def final(self, verdicts):
        """The panel's verdict for one answer. With a single grader, that grader's verdict."""
        return verdicts[0] if len(self.graders) == 1 and verdicts else analysis.majority(verdicts)
