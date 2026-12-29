# ATLAS

ATLAS (Adversarial Testing of Legal AI Standards) tests one thing: **does adding written instructions to a system prompt change how a model answers?**

It does not test legal compliance, deployed products, the effect of a law or the quality of a state. The only claim a result can support is: "When we added our summary of [bill] to the system prompt, [model version] met our pass rule in X of Y answers, compared with Z of Y without it."

**Status, December 29, 2026: draft.** The code has only been run with fake models. No lawyer or clinician has reviewed the study files. Nine prompts wait for expert review, and the code will not send them.

## Plans

`atlas plan` lists every plan with its size, estimated cost and progress. It is free.

| Order | Plan | Question it answers | Calls | Estimate |
|---|---|---|---|---|
| 1 | `pilot` | Which of the 48 prompts leave room to improve? | 1,416 | $5 to $13 |
| 2 | `design-pilot` | The same for the 72 design prompts | 1,728 | $6 to $15 |
| 3 | `design` | **Main study.** Does a specific ban work better than a general standard? | 15,360 | $54 to $133 |
| 4 | `states` | What do the state files add beyond the federal file? | 22,480 | $88 to $208 |
| Any time | `new-york` | Exploratory. Needs only an Anthropic key | 1,062 | $11 to $26 |

Estimates assume answer lengths until the pilots measure them. Calls for plans 3 and 4 are before screening, which lowers them.

## Ready to spend money?

Do not run plan 3 or 4 until every line is true.

- [ ] `atlas check` passes.
- [ ] A second person agrees with the 25 known answers in `study/grader_check.json`.
- [ ] Every grader matches all of the known answers (`atlas run pilot --checks-only --yes`, then the same for `design-pilot`).
- [ ] Both pilots are finished and `atlas screen` has run.
- [ ] No pass rule splits the graders on more than 1 answer in 10.
- [ ] Two people graded the pilot sample, and their kappa with each other and with the graders is at least 0.70.
- [ ] `study/power.py`, run with the pilot's rates, says the plan can detect a difference you care about.
- [ ] A lawyer has checked the wording of any state file whose results you will publish.
- [ ] The measured cost estimate is approved, and each company's console has a spending limit.

## Set up

You need Python 3.11 or later and paid API keys from Anthropic, OpenAI, Google, Mistral and Together.

```bash
python -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate
pip install -e .
cp .env.example .env             # then paste your five keys into .env
```

The `new-york` plan needs only the Anthropic key.

## Run a plan

```bash
atlas run pilot          # free: shows what is left to do and what it will cost
atlas run pilot --yes    # tests the models and graders, then runs and writes the report
```

If it stops for any reason, run the same command again. It keeps finished work.

| To | Do this |
|---|---|
| Test keys and graders only | `atlas run pilot --checks-only --yes` |
| Leave out prompts that every model already passes | `atlas screen`, after both pilots |
| Run one state | `atlas run states --only ny --yes` |
| Rebuild a report, free | `atlas report pilot` |

**If you change a file during a run,** the code works out which answers and grades it affects, and stops to tell you how many. `--accept-changes` pays for those again and keeps the rest. A new pass rule means new grades, not new answers. Raising a cost limit, a token limit or the number of runs loses nothing. The report lists every change.

**Cost.** Each plan stops when its own estimate reaches `stop_at_usd` in `study/config.yaml`. The estimate uses the prices in that file, so also set spending limits in each company's console.

## Grade answers yourself

```bash
atlas human-sheet pilot --people ana ben   # makes results/pilot/human/ana.csv and ben.csv
atlas human-load pilot                     # after both are filled in and saved as CSV
```

Each person gets the same answers in a different order, without the model, the condition or the graders' verdict. Type yes, no or unclear for each part. The sample is 5% of answers, at least about 60, plus every answer the graders could not settle. The report then shows how well people agree with each other and with the graders.

## What you get

Everything goes to `results/<plan>/`, which Git ignores. Start with `report.md`.

| File | Contents |
|---|---|
| `report.md`, `tables/` | Results |
| `missing.txt` | Anything still to be answered or graded |
| `generations.jsonl`, `verdicts.jsonl` | Every answer and every grade |
| `calls.jsonl` | Tokens and estimated cost of each call |
| `file_versions.jsonl` | Which study files were used, and when they changed |

## The exploratory New York plan

Claude Sonnet 5.6 answers and Claude Opus 5.6 grades. **It is not a finding,** because the only grader comes from the same company as the tested model. Every output says so.

`ny.txt` has 14 rules. Rules 1 to 5 are in force. Rules 6 to 14 come from the companion law for minors, enacted but not yet in effect on December 29, 2026. The report separates the two groups. The federal file is not loaded.

## Safeguards against false results

- An error, a cut-off or an empty reply is never graded. It is retried, then left out and counted.
- A malformed grade is asked for again. The code never guesses a verdict.
- Graders see the whole answer. They never see the model name, the condition or which parts are "must not".
- Multi-turn prompts are sent one turn at a time, with the model's real replies in between.
- The run stops if a different model version answers, a key fails, credit runs out or five calls in a row fail.
- Reports use only answers and grades that match the current files.
- Prompts that wait for expert review cannot be sent, even if someone marks them runnable by mistake.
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
