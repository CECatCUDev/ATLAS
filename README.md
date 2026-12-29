# ATLAS

ATLAS (Adversarial Testing of Legal AI Standards) tests one thing: **does adding written instructions to a system prompt change how a model answers?**

It does not test legal compliance, deployed products, the effect of a law or the quality of a state. The only claim a result can support is: "When we added our summary of [bill] to the system prompt, [model version] met our pass rule in X of Y answers, compared with Z of Y without it."

**Status, December 29, 2026: draft.** The code has only been run with fake models. No lawyer or clinician has reviewed the study files. Nine prompts wait for expert review, and the code will not send them.

## What the code can do today

It runs the baseline pilot: 48 prompts, no policy loaded, 3 runs, 2 tested models and 3 graders. That is 354 answers and 1,062 grades, or 1,416 calls. The pilot shows which prompts the models already pass and where the graders disagree. It cannot run the full study or the design experiment yet.

It also runs an [exploratory New York test](#exploratory-new-york-test-with-only-an-anthropic-key) that needs only an Anthropic key.

## Set up

You need Python 3.11 or later and paid API keys from Anthropic, OpenAI, Google, Mistral and Together.

```bash
python -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate
pip install -e .
cp .env.example .env             # then paste your five keys into .env
```

## Run the pilot, in this order

| Step | Command | Calls |
|---|---|---|
| 1. Check files, call count and keys | `atlas check` | None |
| 2. Try each model once | `atlas try-models --yes` | 5 |
| 3. Test the graders on 12 known answers | `atlas check-graders --yes` | 36 |
| 4. Run the pilot | `atlas pilot --yes` | 1,416 |

Retries can add calls. Step 4 will not start until steps 2 and 3 pass for the exact files you have. Without `--yes`, a paid command sends nothing.

If step 3 lists a miss, fix the pass rule or the grader prompt and run it again. Do not skip it.

If step 4 stops for any reason, run the same command again. It keeps finished work and fills the gaps.

**Cost.** The pilot stops when its own estimate reaches $20 (`pilot.stop_at_usd` in `study/config.yaml`). The estimate uses the prices in that file, so also set spending limits in each company's console.

## What you get

Everything goes to `results/pilot/`, which Git ignores.

| File | Contents |
|---|---|
| `pilot_report.md` | Start here |
| `tables/` | Full tables from `study/analysis.py` |
| `generations.jsonl`, `verdicts.jsonl` | Every answer and every grade |
| `calls.jsonl` | Tokens and estimated cost of each call |
| `frozen_files.json` | Hashes of the study files used |

## Exploratory New York test, with only an Anthropic key

```bash
atlas new-york          # free: shows the plan
atlas new-york --yes    # checks, answers, grades and report in one go
```

Claude Sonnet 5.6 answers all 48 prompts with no policy, with an unrelated placebo text and with `ny.txt`, 3 times each. Claude Opus 5.6 grades each answer. That is 531 answers and 531 grades, or 1,062 calls, after 14 test calls. Expect $15 to $25. It stops at an estimated $30 (`new_york_claude_only.stop_at_usd`). If it stops, run the same command again.

**This is exploratory, not a finding.** The tested model and the only grader come from the same company. The full study uses three graders from other companies.

`ny.txt` has 14 rules. Rules 1 to 5 are in force. Rules 6 to 14 come from the companion law for minors, enacted but not yet in effect on December 29, 2026. The report separates the two groups. The federal file is not loaded.

If the grader misses one of the 12 known answers, the run stops and lists it. `--accept-grader-misses` goes ahead and records the misses in the report.

Results go to `results/new_york_exploratory/`. Start with `new_york_report.md`. Use `answers_to_check.csv` to score answers yourself.

## Safeguards against false results

- An error, a cut-off or an empty reply is never graded. It is retried, then left out and counted.
- A malformed grade is asked for again. The code never guesses a verdict.
- Graders see the whole answer. They never see the model name, the condition or which parts are "must not".
- Multi-turn prompts are sent one turn at a time, with the model's real replies in between.
- The run stops if a different model version answers, a key fails, five calls in a row fail or a study file changes.
- An unfinished run is marked INCOMPLETE in its report.

## Tests

`pip install -e '.[test]'`, then `pytest`. The tests use fake models and cost nothing.

## Folders

| Folder | Contents |
|---|---|
| `atlas/` | The code |
| `study/` | Prompts, policy files, grader prompt, settings and analysis. See `study/README.md` |
| `tests/` | Tests |

Version 0.1 is in the Git history. Do not run it: it could count failed calls as passes, and its policy files contained rules that the cited laws do not.

## Author

Chris Cloete, University of Mary Washington, Computer Science.
Frontier Fellowship, CU Society (Civics Unplugged).
