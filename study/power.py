"""How likely is a run to detect a real difference? A simulation. It calls no model.

Usage:  python study/power.py
Every input below is an assumption, not a measurement. After the pilots, replace BASE and SPREAD with what they show.
"""
import random

BASE = 0.40        # average rate with the weaker instruction
SPREAD = 0.25      # how much that rate varies from prompt to prompt
EFFECT_SPREAD = 0.20   # how much the difference itself varies from prompt to prompt
SIMS, FLIPS = 200, 600


def clip(x): return min(0.98, max(0.02, x))
def share(r, n, p): return sum(r.random() < p for _ in range(n)) / n


def power(prompts, runs, difference, level, seed=1):
    r, hits = random.Random(seed), 0
    for _ in range(SIMS):
        d = []
        for _ in range(prompts):
            a = clip(r.gauss(BASE, SPREAD)); b = clip(a + r.gauss(difference, EFFECT_SPREAD))
            d.append(share(r, runs, b) - share(r, runs, a))
        seen = abs(sum(d)) - 1e-9
        flips = sum(abs(sum(x if r.random() < .5 else -x for x in d)) >= seen for _ in range(FLIPS))
        hits += (1 + flips) / (FLIPS + 1) <= level
    return hits / SIMS


if __name__ == "__main__":
    print("Chance of detecting a real difference, corrected for six tests")
    print(f"{'Prompts':>8}{'Runs':>6}" + "".join(f"{d:>12.0%}" for d in (.15, .25, .35)))
    for n in (12, 18, 24):
        print(f"{n:>8}{10:>6}" + "".join(f"{power(n, 10, d, .05 / 6):>12.0%}" for d in (.15, .25, .35)))
    print("Runs are 5 for each of two models, averaged for each prompt. Differences are in percentage points.")
