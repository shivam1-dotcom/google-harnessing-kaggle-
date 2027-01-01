"""An opening read remains evidence if the brief later names the same path."""

import pytest

from axiom.checks.numeric_format import NumericLine
from axiom.requirements import Contracts

PATH = "/app/trials.txt"
VERBS = ["Read", "Please use", "Open", "Inspect", "Consult", "Examine", "Refer to"]


@pytest.mark.parametrize("opening", VERBS)
@pytest.mark.parametrize("ref", ["trials.txt", "./trials.txt", "'/app/trials.txt'"])
@pytest.mark.parametrize("verb", ["Save", "Record", "Write", "Store"])
def test_unqualified_overwrite_requires_an_explicit_update(opening, ref, verb):
    brief = f"{opening} {ref}. {verb} the response in ms to trials.txt as a bare number."
    c = Contracts.parse(brief, "/app")
    assert c.sources == {PATH}
    assert set(c.outputs) == {PATH}
    with pytest.raises(ValueError, match="protected"):
        c.permit("trials.txt")
    assert c.permit(PATH, explicit_update=True) == PATH
    assert NumericLine.from_task(c) is None


@pytest.mark.parametrize("opening", VERBS)
@pytest.mark.parametrize("ref", ["trials.txt", "./trials.txt", "'/app/trials.txt'"])
def test_withheld_opening_survives_action(opening, ref):
    brief = f"{opening} {ref}. Do not open this file. Write trials.txt."
    c = Contracts.parse(brief, "/app")
    assert PATH not in c.sources
    assert PATH in c.excluded and PATH in c.denied
    with pytest.raises(ValueError):
        c.permit(PATH, explicit_update=True)


@pytest.mark.parametrize("opening", VERBS)
def test_an_independent_destination_is_available(opening):
    c = Contracts.parse(
        f"{opening} trials.txt. Save the response in ms to result.txt as a bare number.", "/app"
    )
    assert c.sources == {PATH} and c.permit("result.txt") == "/app/result.txt"
    assert NumericLine.from_task(c) == NumericLine("/app/result.txt", "", None)
    with pytest.raises(ValueError):
        c.permit(PATH, explicit_update=True)
