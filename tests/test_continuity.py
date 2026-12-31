"""Bounds, signed mass continuity and coupled review without inventing a direction."""

from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.checks.continuity import LIMITATION, bind_continuity
from axiom.checks.steady import bind_steady
from axiom.forms import prepare
from axiom.project import MethodHolds, complete
from axiom.repair import Regression, RejectedMethod
from axiom.schedules import Schedule
from tests.memory import project
from tests.test_steady import DUCT, setup

OPEN = DUCT.replace("uniform axial velocity", "uniform speed")
VOLUME = "/app/volume.txt"
MASS = "/app/mass.txt"
SPARE = "/app/reference.txt"


def fixture(policy="E", volume="width*height*velocity", mass="density*flow", stale=False):
    obj, mem, plan = setup(DUCT, policy)
    obj.io.contracts.instruction = OPEN
    for item in plan["inputs"]:
        if stale and item["key"] == "density":
            item["value"] /= 2
    for item in plan["calculations"]:
        item["expression"] = mass if item["key"] == "mass_flow" else volume
    return obj, mem, plan


def split():
    _, mem, plan = fixture(stale=True)
    plan["outputs"] = [
        dict(path=VOLUME, text="Volume {{flow}} L/s"),
        dict(path=MASS, text="Mass {{mass_flow}} kg/s"),
        dict(path=SPARE, text="Reference {{spare}} mm"),
    ]
    text = OPEN + " Read primary.txt. Write volume.txt, mass.txt and reference.txt."
    p, m = project(mem.files, text, "E")
    p.plan(**plan)
    return p, m


@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize(
    "volume",
    [
        "width*height*velocity",
        "width*height*velocity/2",
        "-width*height*velocity",
        "width*height*velocity/3",
        "(width-width)*height*velocity",
    ],
)
def test_equality_is_not_required(policy, volume):
    p, _, plan = fixture(policy, volume)
    p.plan(**plan)
    assert p.check_limits == [LIMITATION]
    limit, balance = p.physical(probe=True)
    assert limit.state == balance.state == State.PASS
    assert limit.expected == "at most 0.005" and limit.tolerance == "exact"
    assert balance.unit == "kg/s" and balance.evidence[-1] == "flow"
    assert all(law.candidate() is None for law in p.relations)
    assert p.report()["verification_limits"] == [LIMITATION]


@pytest.mark.parametrize(
    "wrong,ratio,kind",
    [
        ("height*width*velocity*1.0000000000001", "flow*density", "flow"),
        ("height*width*velocity*(-1.2)", "flow*density", "flow"),
        ("height*width*velocity", "flow*density*0.9999999999999", "mass_flow"),
        ("height*width*velocity", "-flow*density", "mass_flow"),
        ("height*width*velocity", "flow*density*width/height", "mass_flow"),
        ("height*height*velocity", "flow*density", "flow"),
        ("height*width*velocity/2", "density*height*width*velocity", "mass_flow"),
    ],
)
def test_falsifiable_limits_and_exact_dependency_challenges(wrong, ratio, kind):
    p, m, plan = fixture("E", wrong, ratio)
    with pytest.raises(RejectedMethod) as rejection:
        p.plan(**plan)
    check = rejection.value.check
    assert check.key == "physical/" + kind and check.state == State.FAIL
    assert set(check.outputs) == {"/app/balance.txt", "/app/quantities.csv"}
    assert not m.promoted
    ordinary, _, plan = fixture("B", wrong, ratio)
    ordinary.plan(**plan)
    assert ordinary.relations == ()


def test_joint_review_does_not_depend_on_topological_tie_breaking():
    p, _, plan = fixture(mass="width*height*velocity*density")
    for calc in plan["calculations"]:
        if calc["key"] == "flow":
            calc["key"] = "volume_flow"
    for spec in plan["outputs"]:
        if "text" in spec:
            spec["text"] = spec["text"].replace("{{flow}}", "{{volume_flow}}")
        else:
            for row in spec["rows"]:
                row[1] = row[1].replace("{{flow}}", "{{volume_flow}}")
    p.plan(**plan)
    assert list(p.contributing(p.relations[1])) == ["mass_flow", "volume_flow"]
    assert all(c.state == State.PASS for c in p.physical(probe=True))
    p.calcs["volume_flow"]["expression"] = "width*height*velocity/2"
    assert p.physical(probe=True)[1].state == State.FAIL


def test_frame_conflict_cannot_earn_a_clean_relation():
    p, _, plan = fixture()
    p.plan(**plan)
    p.facts["density"] = replace(p.facts["density"], frame="external")
    p.facts["flow"] = replace(p.facts["flow"], frame="internal")
    assert p.physical()[1].state == State.UNKNOWN


@pytest.mark.asyncio
async def test_review_both_rates_but_regenerate_only_mass_when_density_changes():
    p, m = split()
    assert p.graph.outputs("density") == (MASS,)
    assert set(p.graph.review_outputs("density")) == {VOLUME, MASS}
    assert p.graph.checked["constraint/mass_flow"] == {"mass_flow", "flow"}
    assert "physical/mass_flow" in p.graph.nodes["calc/flow"].checks
    await p.first_save()
    initial = {k: m.files[k] for k in (VOLUME, MASS, SPARE)}
    await p.audit()
    assert p.repairs == 1 and p.recomputed == ["mass_flow"] and p.regenerated == [MASS]
    assert p.changed == [MASS] and m.files[MASS] == b"Mass 4.9 kg/s\n"
    assert all(m.files[k] == initial[k] for k in (VOLUME, SPARE))
    assert complete(p.checks) and not p.graph.stale
    assert m.requests.count(("read", VOLUME)) >= 3
    assert sum(k == SPARE for _, k, _ in m.promoted) == 1


def test_failed_joint_check_protects_both_results_and_releases_only_on_another_joint_plan():
    p, m, plan = fixture(mass="density*flow*1.1")
    with pytest.raises(RejectedMethod) as rejection:
        p.plan(**plan)
    holds = MethodHolds()
    holds.remember(p, rejection.value.check)
    assert set(holds.pending) == set(p.specs)
    manual, _, other = fixture("B")
    manual.plan(**other)
    with pytest.raises(Regression):
        holds.require(p.specs, manual)
    proper, _, new = fixture()
    proper.plan(**new)
    holds.require(proper.specs, proper)
    assert not m.promoted


@pytest.mark.parametrize(
    "edit",
    [
        "unsteady",
        "constant air density if approved",
        "at an angle",
        "swirl",
        "parallel",
        "at an inclined inlet",
        "bypass",
        "oblique flow",
        "multiple ducts",
        "variable density",
        "with a blockage",
        "peak",
        "nonuniform",
        "under pUlSeD conditions",
    ],
)
def test_explicit_qualifications_leave_the_case_open(edit):
    p, _, plan = fixture()
    p.io.contracts.instruction += " " + edit + "."
    p.plan(**plan)
    assert not p.relations


def test_disjoint_evidence_and_directional_labels_require_further_interpretation():
    p, _, plan = fixture()
    catalog = {v["key"]: v for v in plan["inputs"]}
    aliases = {k: k for k in catalog}
    columns = {"flow": ("Flow", "m3/s"), "mass": ("Mass", "kg/s")}

    def bind(text):
        return bind_continuity(text, catalog, aliases, columns)

    assert len(bind(OPEN)) == 2 and not bind(DUCT)
    assert not bind_steady(OPEN, catalog, aliases, columns)
    assert len(bind_steady(DUCT, catalog, aliases, columns)) == 2
    assert not bind(OPEN.replace("uniform speed", "uniform axial speed"))
    assert not bind(OPEN.replace("fully open", "open"))
    assert not bind(OPEN.replace("constant fluid density", "a density estimate"))
    assert not bind(OPEN.replace("and mass flow rate", "only"))
    catalog["width"]["sources"][0]["match"] = {"id": "3"}
    assert not bind(OPEN)
    catalog["width"]["sources"][0].pop("match")
    catalog["velocity"]["sources"][0]["field"] = "axial speed"
    assert not bind(OPEN)


@pytest.mark.asyncio
async def test_multirecord_form_pairs_rates_within_each_identifier():
    text = (
        OPEN
        + """
Read register.csv. Write rates.csv. Use one row per Asset ID in the order of register.csv.
Asset ID,Flow (L/s),Mass (kg/s)"""
    )
    data = (
        b"Asset ID,Width (cm),Height (cm),Speed (m/s),Density (kg/m3),Revision,Status\n"
        b"N41,10,20,5,1.2,V3,approved\nN4,20,20,3,1.1,V3,approved\n"
    )
    p, m = project({"/app/register.csv": data}, text, "E")
    view = await prepare(p.io, p.budget)
    assert isinstance(view, Schedule)
    args = {"flow": "width*height*speed", "mass": "density*flow"}
    compiled = view.compile(args)
    p.plan(**compiled)
    assert len(p.relations) == 4
    pairs = [r for r in p.relations if r.related]
    assert len(pairs) == 2 and set(pairs[0].targets).isdisjoint(pairs[1].targets)
    assert all(c.state == State.PASS for c in p.physical(probe=True))
    await p.first_save()
    await p.audit()
    assert complete(p.checks)
    assert m.files["/app/rates.csv"].splitlines()[1:] == [b"N41,100,0.12", b"N4,120,0.132"]
