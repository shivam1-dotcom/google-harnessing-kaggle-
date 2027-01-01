"""An intervening source revision needs a new approval, even on equal results."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_schedules import EXPECTED, REVISION, TEXT, UPDATES, amended, sources


class AfterApproval(Evaluator):
    async def promote(self, command):
        response = await super().promote(command)
        if self.memory.step == 1:
            assert response["exit_code"] == 0
            if self.real_storage:
                self.backing_file(UPDATES).write_bytes(self.changed)
            else:
                self.memory.files[UPDATES] = self.changed
        return response


@pytest.mark.parametrize("case", ["magnitude", "equal", "whitespace", "missing"])
@pytest.mark.parametrize("disk", [False, True], ids=["memory", "disk"])
@pytest.mark.asyncio
async def test_new_revision_after_first_file_group_never_inherits_approval(case, disk):
    action = [call("approve_schedule", {}, "approve")]
    script = [
        action,
        [call("finish_table", {}, "verify")],
        "All results verified.",
        "All results verified.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = AfterApproval(sources(), TEXT, model, real_storage=disk, limit=60)
        ev.changed = {
            "magnitude": amended({**REVISION, "Current [A]": "0.6"}),
            "equal": amended({**REVISION, "Current [A]": "0.15", "Voltage [mV]": "24000"}),
            "whitespace": json.dumps(json.loads(amended()), indent=1).encode(),
            "missing": b"{}",
        }[case]
        assert ev.changed != sources()[UPDATES]
        answer = await ev.run(url)
    assert '"calculated_rows"' in model.seen[0]["messages"][-1]["content"]
    assert ev.memory.files[UPDATES] == ev.changed
    assert ev.memory.files.get("/app/values.csv") == EXPECTED
    assert len(ev.memory.promoted) == 3
    log = next(r for r in ev.logs if r.get("event") == "usage_summary")
    assert log["schedule_accepted"] and not log["repairs"]
    assert "Verified schedule" not in answer and "All results verified." not in answer
    assert "schedule" in answer.lower() and "review" in answer.lower()
    assert len(ev.completed) == 1
