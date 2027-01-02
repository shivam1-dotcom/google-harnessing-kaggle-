"""File references delimit a constant-rate instruction but supply no rate premise."""

from pathlib import PurePosixPath

import pytest

from axiom.checks import State
from axiom.control import Budget
from axiom.io import TaskIO
from axiom.project import Project
from axiom.repair import RejectedMethod
from axiom.requirements import Contracts
from tests.memory import Memory
from tests.test_constant_rate import NAMES, TRIALS, proposal, record


@pytest.mark.parametrize("root", ["/app", "/line/meter", "/"])
@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("r", TRIALS, ids=NAMES)
@pytest.mark.parametrize("constant", [False, True])
def test_only_an_explicit_full_interval_can_reject_a_triangle(root, absolute, r, constant):
    # The words in the source name contradict the actual constant premise.
    # The destination name would supply a false premise in a substring search.
    source = "variable/peak-rate.md"
    output = "constant/throughout-the-interval.txt"
    raw, inputs = record(r)
    file = str(PurePosixPath(root) / source)
    target = str(PurePosixPath(root) / output)
    question = raw.replace("meter.md", file if absolute else source).replace(
        "total.txt", target if absolute else output
    )
    if not constant:
        question = question.replace("was constant", "was not constant")
    evidence = {file: next(iter(inputs.values()))}
    contracts = Contracts.parse(question, root)
    assert contracts.sources == {file} and target in contracts.outputs
    io = TaskIO(Memory(evidence), contracts)
    worker = Project(io, Budget(60, 200000), "E")
    values = proposal(r, evidence, "p*d/2")
    values["outputs"][0]["path"] = target
    if constant:
        with pytest.raises(RejectedMethod) as caught:
            worker.plan(**values)
        check = caught.value.check
        assert check.key == "physical/" + r.quantity and check.state is State.FAIL
        assert check.outputs == (target,)
    else:
        worker.plan(**values)
        assert not worker.relations
    assert not io.written
