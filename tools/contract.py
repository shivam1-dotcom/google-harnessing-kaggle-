"""No-provider transport check using the configured model ID and public kit environment builder."""

from __future__ import annotations

from tests.fixtures import beam
from tests.simulator import Evaluator, Model, call, server

from .audit import KIT_SHA, ROOT, digest, head, is_clean, validate_config
from .experiment import actual


async def check(kit):
    config = validate_config(kit)
    from kit import models, protocol

    if config.model.provider != "google-cloud":
        raise ValueError("this transport diagnostic expects the proposed sponsored configuration")
    inputs, instruction, plan = beam()
    script = [
        [call("read_file", {"path": "z.csv"}, "alpha"), call("read_file", {"path": "a.csv"}, "beta")],
        [call("linked_outputs", plan, "chain")],
        "Linked outputs inspected.",
    ]
    async with Model(script) as model:
        model.deployment = config.model.name
        env = {**config.env, **models.environment(config.model, model.key, model.url)}
        if env["MODEL_BASE_URL"] != model.url or env["OPENAI_BASE_URL"] != model.url:
            raise ValueError("expected the isolated loopback origin")
        async with server(model, config.env["AXIOM_POLICY"], injected=env) as url:
            trial = Evaluator(inputs, instruction, model, real_storage=True)
            trial.reference = protocol
            final = await trial.run(url)
            output = trial.memory.files
            if "Unresolved" in final or not actual(output, 6.5, 8) or len(model.seen) != 3:
                raise ValueError("transport or verified readback failed")
            calls = model.seen[1]["messages"][2]["tool_calls"]
            if [c["id"] for c in calls] != ["alpha", "beta"] or not all(
                c["extra_content"]["google"]["thought_signature"] == "opaque-" + c["id"] for c in calls
            ):
                raise ValueError("tool IDs or opaque continuation fields changed")
            if any(
                req["model"] != config.model.name
                or req.get("reasoning_effort") != config.env["REASONING_EFFORT"]
                or req["max_tokens"] != int(config.env["MAX_OUTPUT_TOKENS"])
                or req.get("tool_choice") != "auto"
                or not req.get("tools")
                for req in model.seen
            ):
                raise ValueError("model, tools, effort or generation cap changed")
            if any(f["model"] != config.model.name for f in trial.frames if f["type"] == "usage"):
                raise ValueError("model attribution changed")
            return dict(
                scope="Scripted loopback with real kit environment and protocol functions. No model inference.",
                live=False,
                kit_sha=KIT_SHA,
                revision=head(ROOT),
                clean=is_clean(ROOT),
                yaml_sha256=digest((ROOT / "submission.yaml").read_bytes()),
                named_model=config.model.api,
                requested_effort=config.env["REASONING_EFFORT"],
                observed_effort=trial.logs[-1]["observed_effort"],
                policy=trial.logs[-1]["policy"],
                calls=len(model.seen),
                frames=len(trial.frames),
                protocol=protocol.VERSION,
                script_verified=True,
                opaque_continuation_preserved=True,
                startup_s=round(model.startup, 4),
                run_s=round(trial.wall, 4),
            )
