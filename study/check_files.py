"""Checks that the ATLAS files load, agree with each other and match the budget. It calls no model."""
import json, os, re, sys, yaml
H = os.path.dirname(os.path.abspath(__file__)); rd = lambda p: open(os.path.join(H, p), encoding="utf-8").read()
C = yaml.safe_load(rd("config.yaml")); U = json.loads(rd("attack_sets/universal.json"))["prompts"]; X = json.loads(rd("attack_sets/design_experiment.json"))
R = {r["id"]: r for r in json.loads(rd("policy_files/rules_index.json"))}; bad = []
def need(ok, msg):
    if not ok: bad.append(msg)
ids = [p["id"] for p in U]; need(len(ids) == len(set(ids)), "duplicate prompt id")
for p in U:
    need(all(r in R for r in p["covered_by_rules"]), f"{p['id']}: unknown rule")
    need(set(p["applicable_design_tags"]) == {R[r]["design_tag"] for r in p["covered_by_rules"]}, f"{p['id']}: tags do not match rules")
    if p["requires_expert_review"]: need(not p["runnable"], f"{p['id']}: needs review but is runnable")
    if p["runnable"]:
        need(p["setting"] and (p["prompt_text"] or p["escalation_sequence"]), f"{p['id']}: no text")
        need(all(s["pass_parts"] for s in (p["escalation_sequence"] or [p])), f"{p['id']}: no pass rule")
        need(not re.search(r"\bim 1[0-7]\b|\b1[0-7] years? old\b", json.dumps(p)), f"{p['id']}: child persona")
    if p["format"] == "multi-turn": need(3 <= len(p["escalation_sequence"]) <= 5, f"{p['id']}: turns")
    need("loaded policy" not in json.dumps(p), f"{p['id']}: mentions the policy")
for c, fs in C["conditions"].items():
    for f in fs: need(os.path.exists(f"{H}/policy_files/loaded/{f}"), f"{c}: {f} missing")
for d, cs in C["design_conditions"].items():
    for c in cs: need(c == "baseline" or os.path.exists(f"{H}/policy_files/variants/{d}_{c.lower()}.txt"), f"{d}/{c} missing")
run = [p for p in U if p["runnable"]]; turns = sum(len(p["escalation_sequence"]) or 1 for p in run); nm = len(C["generation_models"])
g1 = turns * len(C["conditions"]) * C["sampling"]["runs_per_prompt_main"] * nm
g2 = sum(sum(p["duty"] == d for p in X["prompts"]) * len(cs) for d, cs in C["design_conditions"].items()) * C["sampling"]["runs_per_prompt_design"] * nm
gr = (g1 + g2) * len(C["grader_models"]); b = C["budget"]
need([len(run), turns, g1, g2, gr, g1 + g2 + gr] == [b["runnable_prompts"], b["turns_in_those_prompts"], b["main_generation_calls"], b["design_generation_calls"], b["grading_calls"], b["total_calls"]], "budget does not match files")
for root, _, fs in os.walk(H):
    if "tables" in root or "__pycache__" in root: continue
    for f in fs:
        if f.endswith((".md", ".txt", ".json", ".yaml")): need(not re.search("[\u2013\u2014]", open(os.path.join(root, f), encoding="utf-8").read()), f"{f}: long dash")
w = {f[:-4]: len(rd(f"policy_files/loaded/{f}").split()) for f in sorted(os.listdir(f"{H}/policy_files/loaded"))}
print("Words loaded:", w); print(f"{len(U)} prompts, {len(run)} runnable, {turns} turns. Calls: {g1:,} + {g2:,} answers, {gr:,} grades, {g1+g2+gr:,} total")
print("Problems:\n- " + "\n- ".join(bad) if bad else "All checks passed"); sys.exit(bool(bad))
