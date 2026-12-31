"""Only complete input lists justify gathering several files before inference."""

import pytest

from axiom.forms import positive_inputs, prepare_notice
from axiom.requirements import Contracts, source_list
from tests.memory import project
from tests.test_notices import FILES, PATH, TEXT


@pytest.mark.parametrize(
    "verb", ["Consult", "use", "Please Open", "please REFER TO", "INSPECT", "read", "Examine"]
)
@pytest.mark.parametrize("conjunction", [" and ", ", ", ", and "])
def test_source_paths_are_inputs_not_an_edit_request(verb, conjunction):
    t = f'{verb} "Plant a.csv"{conjunction}output/input.tsv. Write answer.md.'
    c = Contracts.parse(t, "/app")
    assert c.sources == {"/app/Plant a.csv", "/app/output/input.tsv"}
    assert set(c.outputs) == {"/app/answer.md"}
    assert c.opening_list.paths == ("/app/Plant a.csv", "/app/output/input.tsv")
    assert positive_inputs(c)
    for p in c.sources:
        with pytest.raises(ValueError):
            c.permit(p)
    assert c.permit("answer.md") == "/app/answer.md"


@pytest.mark.parametrize(
    "text",
    [
        "Inspect f.csv and h.csv only when needed.",
        "Inspect f.csv to produce h.csv.",
        "Open the file f.csv and h.csv.",
        "Check this. Inspect f.csv and h.csv.",
        "Inspect /mnt/elsewhere.csv and h.csv.",
        "Inspect a.csv and ../up.csv.",
        "Consult a.csv and https://outside.invalid/path.csv.",
        "Inspect f.csv, h.csv, b.csv, m.csv, n.csv, p.csv and z.csv.",
        "Read f.csv and 3.12.4.",
        "Read a.csv and b.csv on sheet Operations.",
        "Never consult a.csv and b.csv.",
        "The open issues are a.csv and b.csv.",
        "Open a.csv and b.csv or none of the above.",
        "Access example. Read z.csv.",
        "Read a.csv.",
    ],
)
def test_indeterminate_opening_not_bound_as_a_register(text):
    assert source_list(text, "/app") is None


@pytest.mark.parametrize(
    "extra",
    [
        "Do not change either file.",
        "Do not alter them.",
        "Do not edit both files.",
        "Both files must never be overwritten.",
        "Keep both files intact.",
        "Leave a.csv unopened.",
        "Do not open any external file.",
        "The readings require review.",
        "Authorization is required to issue a result.",
        "Leave both files in their original units.",
        "Do not use them as output.",
    ],
)
def test_other_restrictions_do_not_withhold_the_input_pair(extra):
    c = Contracts.parse("Inspect regional.csv and spot.csv. " + extra, "/app")
    assert not set(FILES) & c.excluded


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        "Do not open them.",
        "Never inspect either record.",
        "Leave these files unopened.",
        "Permission is required before reading either of the files.",
        "Neither file may be inspected.",
        "Neither register may be consulted.",
        "Wait for my permission before accessing these input files.",
        "Access to these registers is denied.",
        "Both files must never be consulted.",
        "Those documents must not be inspected.",
        "Leave both files unopened.",
        "Do not access either of them.",
        "Do not open them; write a note instead.",
    ],
)
async def test_no_automatic_or_manual_access_to_a_withheld_pair(extra):
    t = TEXT.replace("Read", "Inspect", 1).replace("spot.csv.", "spot.csv. " + extra, 1)
    p, m = project({**FILES, "/app/extra.txt": b"allowed"}, t)
    assert p.io.contracts.excluded == set(FILES)
    assert not await prepare_notice(p.io, p.budget)
    for path in FILES:
        with pytest.raises(ValueError):
            await p.io.read(path)
    assert not m.requests
    assert await p.io.read("extra.txt") == b"allowed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "Read a.csv or b.csv.",
        "Read a.csv, b.csv, or c.csv.",
        "Consult a.csv or b.csv.",
        "Read a.csv and ./a.csv.",
        "Examine a.csv and b.csv. Only after approval.",
        "Read a.csv and b.csv. Do not open the third file.",
        "Use a.csv and b.csv. If authorized.",
        "Refer to a.csv and b.csv. Request prior permission before opening them.",
    ],
)
async def test_uncertain_permission_leaves_the_decision_with_the_worker(text):
    p, m = project({}, text + " " + TEXT.split("\n", 1)[1])
    assert not positive_inputs(p.io.contracts)
    assert not await prepare_notice(p.io, p.budget)
    assert not m.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "index,term",
    [
        (0, "Do not inspect the first file."),
        (1, "Access to the second register is forbidden."),
        (2, "Leave the third file unopened."),
        (2, "The last document must not be opened."),
    ],
)
async def test_list_order_is_preserved_when_one_input_is_withheld(index, term):
    names = ("z.csv", "t.csv", "a.csv")
    p, m = project(
        {"/app/" + n: n.encode() for n in names}, "Consult " + ", ".join(names) + ". " + term
    )
    assert p.io.contracts.excluded == {"/app/" + names[index]}
    for i, path in enumerate(names):
        if i == index:
            with pytest.raises(ValueError):
                await p.io.read(path)
        else:
            assert await p.io.read(path) == path.encode()
    assert len(m.requests) == 2


@pytest.mark.asyncio
async def test_explicit_read_preserves_citations_despite_reverse_order():
    p, m = project(
        FILES, TEXT.replace("Read regional.csv and spot.csv", "Consult spot.csv and regional.csv")
    )
    notice = await prepare_notice(p.io, p.budget)
    assert notice.path == PATH and set(notice.labels) == {"SP81", "Q03", "V9"}
    assert {path for action, path in m.requests if action == "read"} == set(FILES)
    assert not m.promoted
