# Offline PLE checks

Run from a clean entry on Linux. Follow [Start offline](README.md#start-offline) for the locked CPython 3.12 operator environment. Use a separate, clean [kit at 40357c9](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3) in `../ple`. Keep all logs and inputs in private storage outside both repositories.

## No-cost checks

With cached packages, create the kit environment once. Leave the operator environment unchanged.

```bash
uv venv --offline --python 3.12 ../work/kit
uv pip install --offline --python ../work/kit/bin/python -c requirements-dev.txt -r ../ple/pyproject.toml
```

These commands use public source and scripted loopback traffic. They require no model, credentials, task data or Docker images.

```bash
. ../work/operator/bin/activate
entry=$PWD
python -m tools doctor --offline
python -m tools contract
ruff check .
python -m tools test
python -m tools release-check --source-only
(cd ../ple && ../work/kit/bin/python -m kit validate "$entry")
```

Run each diagnostic below separately. With no exports, expect the kit to exit **1** and full release review to exit **2**.

```bash
(cd ../ple && ../work/kit/bin/python -m kit artifacts "$entry")
python -m tools release-check
```

`validate` checks the configuration. `kit artifacts` reads disk and can accept partial coverage with warnings. The source audit reads Git HEAD and reports artifact problems separately. Without generation records, coverage is **0/29 attempted** and the score is unknown.

Without approved data and compute, stop before any launch. `kit check` can build images and call a model. Even `eval/run.py --artifacts` can fetch tasks and call a judge. `kit artifacts --from` writes to the entry.

## Reviewing an authorized run

- **Capacity.** This project's Linux setup for the [runner](https://github.com/google-research/ple/blob/40357c967e22240509792623c54ffd4a61e044d3/eval/README.md) needs local Docker and Harbor 0.20.0. The runner checks that Harbor's Python imports `websockets` and `kit.harbor_agent`. Check Docker and cgroup limits. The largest documented slot needs 6 CPUs and 16.25 GiB including serve and egress. The default is at least one slot even on a smaller host. Allow about 10 GB for base images plus space for world images. The local model and judge must be reachable from the containers.
- **Source.** The kit resolves `main` of `google/physical-engineerings-last-exam`. A network failure during lookup can select a complete cache. Access refusal is a blocker. The public roster records a historical snapshot. Verify `tasks_repo` and the full `tasks_revision` in `results.json`. `--expect-dataset-revision` checks the observation after a successful launch. It cannot pin the download. Keep `--tasks-dir` studies separate.
- **Trials.** Inspect the exit and files together. Exit 1 can leave partial results and 130 signals interruption. Attempted means the runner recorded a trial path, even for a failed start. An unmeasured placeholder stays unknown. A timeout with graded work can receive a measured zero. Automatic verifier retries stay with their generation attempt. A later `--regrade` can retain the old revision despite different grading inputs, so the importer blocks those replay paths.
- **Evidence.** Follow [Official runs and evidence](README.md#official-runs-and-evidence) on the original completed run. `--no-export` still writes the run's own copy. Import checks the attempt limit, entry copy setting, selected rows, run manifest and kit-reviewed file hashes. A measured task can lack a verified export. Release review compares committed files, executable modes, final message and deletions against the private digest. Trajectories can be omitted. Keep originals intact. For older verified rows without a digest, re-import trusted originals with `--ledger ../work/review-v2.jsonl` and use that ledger throughout.
- **Decision.** Review the real `--check-first` stages and matching receipt. A zero check exit can include skips or a local-only model. Check the stage list, `untested`, `ready` and `unready`. These consistency checks cannot authenticate records or establish host eligibility.
