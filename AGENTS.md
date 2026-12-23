# Campaign Budget Agent: working notes for coding agents

- Layout: `campaign_agent/` (agent), `evaluator/` (independent checks), `prompts/`, `contracts/` (generated schemas), `dataset/` (read-only input), `docs/`. See `README.md` and `docs/ROADMAP.md`.
- Run the tests with `python -m pytest -q`. They use fixtures and need no network or model quota.
- Do not hand-edit `contracts/`; regenerate with `python -m campaign_agent.contracts`.
- The evaluator must not import from `campaign_agent`. It checks the agent only through the documented contracts (`docs/contracts.md`).
- Every number in an output row is computed by code. Models interpret and write prose only; prose numbers must come from fact placeholders.
- Live runs (`python -m campaign_agent run ...`) spend provider quota. Do not start one without being asked.
- Providers that cannot inspect images (`TEXT_ONLY` in `campaign_agent/cli.py`) must not run media cases.
- Do not commit `runs/`, `traces/` or `output.csv` (gitignored).
