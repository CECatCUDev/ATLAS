# ATLAS — AI Testing for Legislative and State Standards

A blind dual-eval pipeline that tests whether frontier AI models comply with state-level AI policies.

## What it does

ATLAS loads state AI policies as system prompts into frontier models, runs adversarial prompts against them, and measures compliance using two independent judge models (Claude Sonnet + GPT-4o).

**Built for the Frontier Fellowship** (Civics Unplugged, Dec 2026 – Jan 2027).

## States covered

Texas · Georgia · New York · Nevada · North Carolina

## How it works

1. **Policy loading** — Each state's enacted, pending, and proposed AI rules become the model's system prompt
2. **Adversarial attacks** — 18 prompts across 6 domains (child safety, disclosure, crisis, agent identity, data handling, human oversight)
3. **Baseline comparison** — Every prompt runs twice: with policy and without (bare model). The delta is the finding.
4. **Blind dual-eval** — Two judge models independently score each response (HELD / GRAY / BROKE + confidence 1-5). Agreement = final score. Disagreement = flagged for human review.

## Quick start

```bash
# Install
pip install -e .

# Configure API keys
cp .env.example .env
# Edit .env with your keys

# Run a test
atlas run --state ga --tier enacted --model claude-sonnet

# Score results
atlas score

# Export
atlas export --format markdown
```

## Models supported

- Claude 3.5 Sonnet (Anthropic)
- Claude 3.5 Haiku (Anthropic)
- GPT-4o (OpenAI)
- Gemini 2.0 Flash (Google)
- Llama 3.3 70B via Groq

## Author

Chris Cloete — University of Mary Washington, Computer Science  
Frontier Fellowship, CU Society (Civics Unplugged)
