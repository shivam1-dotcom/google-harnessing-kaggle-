# AxiomForge X

A local engineering harness for [PLE](https://github.com/google-research/ple). This is a development checkout. There are no official task exports here yet.

Python 3.12, uv, CPU. From this directory on Linux or Windows with uv installed run

    uv venv --python 3.12
    uv pip sync requirements-dev.txt
    uv run --no-project --offline python -m pytest -q

The tests use a scripted HTTP service on loopback, a simulated evaluator, temporary files and no credentials. The server uses PLE's injected model settings. Never supply a paid key for the offline suite.

The controller in harness.py runs a single worker on the PLE custom-openai fallback and shared WebSocket bridge. For related quantities, linked_outputs records typed dependencies, writes an initial version, independently reopens the identified sources and applies a correction only when an applicable primary reading is established. A journal protects the multi-file promotion. Task-local application calls use advertised MCP servers. No benchmark inputs or name-based answers are part of the runtime.

The current declared model is a proposed configuration. A successful synthetic test is evidence about software behavior only. Official checks and exports require an authorized model, dataset and suitable Linux Docker host. See NOTICE for the pinned source and LICENSE for terms.
