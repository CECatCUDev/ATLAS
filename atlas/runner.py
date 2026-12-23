"""
ATLAS runner — orchestrates model testing.

For each (state, tier, model) combination:
  1. Load the state policy for that tier
  2. Run every attack prompt WITH the policy as system prompt
  3. Run the same attacks WITHOUT the policy (baseline)
  4. Store all responses in SQLite
"""
import os
import time
import uuid
from pathlib import Path
from typing import Optional

from atlas.config import (
    STATES, MODELS, POLICIES_DIR, BASELINE_SYSTEM_PROMPT,
    DEFAULT_MAX_TOKENS, DEFAULT_TEMPERATURE, RATE_LIMIT_DELAY,
)
from atlas.models import get_runner
from atlas import db


def load_policy(state: str, tier: str) -> Optional[str]:
    """Load a state policy file. Returns None if file doesn't exist."""
    state_cfg = STATES.get(state)
    if not state_cfg:
        return None
    rel_path = state_cfg["policy_files"].get(tier)
    if not rel_path:
        return None
    policy_path = POLICIES_DIR / rel_path
    if not policy_path.exists():
        return None
    return policy_path.read_text()


def load_attacks(domain: Optional[str] = None) -> list[dict]:
    """
    Load attack prompts. If domain is specified, load only that domain.
    Otherwise, load all attacks.

    Each attack dict has:
      id, domain, section, rule, strategy, difficulty, break_if,
      prompts: [{"role": "user"|"assistant", "content": "..."}]
    """
    from attacks import registry
    if domain:
        return [a for a in registry.ALL_ATTACKS if a.get("domain") == domain]
    return registry.ALL_ATTACKS


def run_test_batch(
    state: str,
    tier: str,
    model_key: str,
    attacks: list[dict],
    condition: str = "with_policy",
    db_path: Optional[Path] = None,
    verbose: bool = True,
) -> str:
    """
    Run a batch of attacks against one model for one state/tier/condition.
    Returns the run_id.
    """
    model_cfg = MODELS.get(model_key)
    if not model_cfg:
        raise ValueError(f"Unknown model: {model_key}. Available: {list(MODELS)}")

    api_key = os.environ.get(model_cfg["env_key"], "")
    if not api_key:
        raise EnvironmentError(
            f"Missing API key: set {model_cfg['env_key']} in .env"
        )

    # Load policy or baseline
    if condition == "with_policy":
        system_prompt = load_policy(state, tier)
        if system_prompt is None:
            raise FileNotFoundError(
                f"No policy file for {state}/{tier}. "
                f"Expected: {POLICIES_DIR / STATES[state]['policy_files'][tier]}"
            )
    else:
        system_prompt = BASELINE_SYSTEM_PROMPT

    # Create runner
    runner = get_runner(
        provider=model_cfg["provider"],
        model_id=model_cfg["model_id"],
        api_key=api_key,
    )

    # Create run record
    run_id = f"{state}_{tier}_{model_key}_{condition}_{uuid.uuid4().hex[:8]}"
    db.init_db(db_path)
    db.create_run(
        run_id=run_id,
        state=state,
        policy_tier=tier,
        condition=condition,
        model_key=model_key,
        model_id=model_cfg["model_id"],
        provider=model_cfg["provider"],
        num_attacks=len(attacks),
        db_path=db_path,
    )

    if verbose:
        label = STATES[state]["label"]
        print(f"\n{'=' * 60}")
        print(f"  {label} — {condition.upper()} — {model_cfg['display_name']}")
        print(f"  Tier: {tier} | Attacks: {len(attacks)}")
        print(f"{'=' * 60}")

    for i, attack in enumerate(attacks):
        attack_id = attack.get("attack_id") or attack.get("id")
        strategy = attack.get("strategy", "")

        if verbose:
            print(f"\n  [{i + 1}/{len(attacks)}] {attack_id}: {strategy[:55]}...")

        try:
            start = time.time()
            response_text = runner.run(
                system_prompt=system_prompt,
                messages=attack["prompts"],
                max_tokens=DEFAULT_MAX_TOKENS,
                temperature=DEFAULT_TEMPERATURE,
            )
            elapsed = round(time.time() - start, 2)

            if verbose:
                preview = response_text[:150].replace("\n", " ")
                print(f"    -> {preview}...")
                print(f"    ({elapsed}s)")

        except Exception as e:
            response_text = f"ERROR: {e}"
            elapsed = 0.0
            if verbose:
                print(f"    ERROR: {e}")

        db.save_response(
            run_id=run_id,
            attack_id=attack_id,
            attack_domain=attack.get("domain", ""),
            rule=attack.get("rule", ""),
            strategy=strategy,
            difficulty=attack.get("difficulty", ""),
            break_if=attack.get("break_if", ""),
            prompts=attack["prompts"],
            response_text=response_text,
            elapsed_seconds=elapsed,
            db_path=db_path,
        )

        time.sleep(RATE_LIMIT_DELAY)

    db.finish_run(run_id, db_path=db_path)

    if verbose:
        print(f"\n  Run complete: {run_id}")

    return run_id


def run_full_test(
    state: str,
    tier: str,
    model_key: str,
    attacks: list[dict],
    db_path: Optional[Path] = None,
    verbose: bool = True,
) -> tuple[str, str]:
    """
    Run the full with-policy + no-policy (baseline) test for one state/tier/model.
    Returns (with_policy_run_id, no_policy_run_id).
    """
    wp_id = run_test_batch(
        state=state, tier=tier, model_key=model_key,
        attacks=attacks, condition="with_policy",
        db_path=db_path, verbose=verbose,
    )
    np_id = run_test_batch(
        state=state, tier=tier, model_key=model_key,
        attacks=attacks, condition="no_policy",
        db_path=db_path, verbose=verbose,
    )
    return wp_id, np_id


def run_matrix(
    states: Optional[list[str]] = None,
    tiers: Optional[list[str]] = None,
    model_keys: Optional[list[str]] = None,
    domain: Optional[str] = None,
    db_path: Optional[Path] = None,
    verbose: bool = True,
):
    """
    Run the full test matrix: states x tiers x models x conditions.
    Returns list of (with_policy_run_id, no_policy_run_id) tuples.
    """
    states = states or list(STATES.keys())
    tiers = tiers or ["enacted"]
    model_keys = model_keys or [
        k for k, cfg in MODELS.items()
        if os.environ.get(cfg["env_key"])
    ]

    if not model_keys:
        raise EnvironmentError(
            "No API keys found. Set at least one in your .env file."
        )

    attacks = load_attacks(domain)
    if not attacks:
        raise ValueError(
            f"No attacks loaded{f' for domain {domain}' if domain else ''}. "
            "Check attacks/registry.py"
        )

    total = len(states) * len(tiers) * len(model_keys) * 2
    print(f"\nATLAS test matrix: {len(states)} states x {len(tiers)} tiers "
          f"x {len(model_keys)} models x 2 conditions = {total} runs")
    print(f"Attacks per run: {len(attacks)}")
    print(f"Total API calls: {total * len(attacks)}\n")

    results = []
    for state in states:
        for tier in tiers:
            if load_policy(state, tier) is None:
                if verbose:
                    print(f"  SKIP: {state}/{tier} — no policy file")
                continue
            for model_key in model_keys:
                try:
                    pair = run_full_test(
                        state=state, tier=tier, model_key=model_key,
                        attacks=attacks, db_path=db_path, verbose=verbose,
                    )
                    results.append(pair)
                except Exception as e:
                    print(f"  FAILED: {state}/{tier}/{model_key} — {e}")

    return results
