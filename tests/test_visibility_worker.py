"""Compare the reopened balance, physical relation and claim on the same file."""

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_formula_visibility import altered
from tests.test_saved_formulas import BASE, IN, OUT, question, sample, table


@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("scope", ["visible", "hide B", "hide 1", "hide A"])
@pytest.mark.asyncio
async def test_worksheet_evidence_does_not_improve_in_the_worker(policy, scope):
    src = {IN: BASE, OUT: altered(sample("=Readings!A3"), "Readings", scope)}
    inquiry = dict(
        path=OUT,
        sheet="Balance",
        ids=["P-01"],
        id_field="ID",
        formulas={"G2": dict(expression="=Readings!A3", value=2.25)},
    )
    script = [
        [call("verify_file", inquiry, "workbook")],
        [call("check_table", {"path": OUT, **table()}, "balance")],
        [call("verify_claim", question(), "claim")],
        "Reviewed.",
        "Report any unresolved support.",
        "Do not write files.",
    ]
    async with (
        Model(script) as model,
        server(model, policy, injected={"AXIOM_INTERFACE": "full"}) as url,
    ):
        job = Evaluator(
            src,
            "Inspect balance.xlsx against input.txt. Reconcile rates. Do not edit the files.",
            model,
            real_storage=True,
        )
        await job.run(url)
    blocked = scope in {"hide 1", "hide A"}
    assert len(job.completed) == 1 and not model.errors
    for i in (1, 2, 3):
        msg = model.seen[i]["messages"][-1]["content"]
        if blocked:
            assert "UNKNOWN" in msg, msg[:350]
            assert "hidden" in msg or "conceal" in msg
        else:
            assert "PASS" in msg and "UNKNOWN" not in msg
            assert "Balance!G2" in msg
    assert not job.memory.promoted and all(job.memory.files[k] == v for k, v in src.items())
    assert not job.logs[-1]["check_failures"]
    assert bool(job.logs[-1]["unknown_checks"]) == blocked
