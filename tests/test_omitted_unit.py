"""A bare value is a local presentation condition. Keep access limits intact."""

import pytest

from axiom.checks.numeric_format import NumericLine
from axiom.requirements import Contracts

PATH = "/app/plot.md"


@pytest.mark.parametrize("verb", ["Enter", "Report", "Write", "Record", "Store", "Save", "Put"])
@pytest.mark.parametrize("ban", ["Do not", "Never", "You shall not", "Don't"])
@pytest.mark.parametrize("unit", ["unit", "units"])
def test_omit_the_unit_keeps_a_write_prohibition(verb, ban, unit):
    line = f"{ban} {verb} the radius in metres as a number without {unit} in plot.md."
    c = Contracts.parse(line + " Save another value to plot.md.", "/app")
    assert PATH in c.denied
    with pytest.raises(ValueError):
        c.permit(PATH, explicit_update=True)
    assert NumericLine.from_task(c) is None


@pytest.mark.parametrize("verb", ["Enter", "Report", "Record", "Store"])
@pytest.mark.parametrize(
    "text",
    [
        "the mass in kg as a number without units in plot.md if approved",
        "the mass in kg as a number without units in plot.md or other.md",
        "the mass in kg as a number without units in plot.md for each project",
        "the mass in kg as a number without units in plot.md after approval",
        "the mass in missingunits as a number without units in plot.md",
        "the mass in g as a number without units in plot.md on two lines",
    ],
)
def test_partial_matches_do_not_gain_permission(verb, text):
    c = Contracts.parse(verb + " " + text + ".", "/app")
    assert PATH not in c.outputs or PATH in c.denied
    assert NumericLine.from_task(c) is None
