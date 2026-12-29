# ATLAS version 2 files

Draft of December 29, 2026. No model has been run. No lawyer or clinician has reviewed it.

| File | What it is |
|------|--------|
| `policy_files/*.md` | Four-part policy files for people to read: federal, placebo, Georgia, Texas, New York, Nevada, and why North Carolina has none |
| `policy_files/loaded/*.txt` | The only text the model sees |
| `policy_files/variants/*.txt` | The same duty written in different designs, plus a placebo |
| `policy_files/rules_index.json` | Every rule with its design tag, scope tag and status |
| `attack_sets/universal.json` | 59 entries: 48 can run, 11 cannot yet |
| `attack_sets/design_experiment.json` | 72 prompts for the design comparison |
| `grader_prompt.md` | Final grader prompt, output schema and verdict logic |
| `grader_check.json` | 25 hand-written answers with the right verdicts, to test the graders |
| `power.py` | Simulates how likely a run is to detect a real difference |
| `skip_prompts.json` | Made by `atlas screen`. Prompts left out because every model already passes them |
| `config.yaml` | Exact model IDs, conditions, plans, cost limits and call counts |
| `analysis_template.md` | The tables, column by column |
| `analysis.py` | Builds the tables from a run folder |
| `check_files.py` | Checks that the files load and agree with each other |

`loaded/place_*.txt` hold only the "taking place in [state]" line. They are the matched controls for the state files.

The code in `../atlas/` runs every plan in `config.yaml` from these files.

To check the files, run `atlas check`.
