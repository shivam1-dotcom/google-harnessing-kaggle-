"""Primary frame labels constrain calculations even when omitted by a worker."""

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import common_frame, read_primary, resolve
from tests.memory import project


def raw(value, label):
    return f"value,unit,frame\n{value},m,{label}\n".encode()


def item(key):
    return dict(key=key, unit="m", sources=[dict(path=key + ".csv")])


@pytest.mark.parametrize("marker", ["TBD", "Pending", "?", "unknown", "-", "n/a", "none", "=reference"])
def test_same_placeholder_does_not_identify_a_shared_frame(marker):
    a = read_primary(raw(4, marker), dict(path="a.csv"))
    assert common_frame([a]) is None
    assert resolve([a], "m", marker).state == State.UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "left,right,saved,requested,expected",
    [
        ("A", "B", "A", "", State.UNKNOWN),
        ("A", "A", "B", "", State.UNKNOWN),
        ("A", "A", "TBD", "", State.UNKNOWN),
        ("A", "A", "A", "", State.PASS),
        ("A", "A", "", "", State.PASS),
        ("A", "A", "", "A", State.UNKNOWN),
        ("A", "", "A", "A", State.UNKNOWN),
        ("", "", "", "", State.PASS),
    ],
)
async def test_saved_ordinate_has_to_match_the_primary_frame(left, right, saved, requested, expected):
    files = {"/app/u.csv": raw(8, left), "/app/v.csv": raw(2, right), "/app/x.csv": raw(6, saved)}
    obj, env = project(files, "Read u.csv and v.csv. Write x.csv.")
    check = await audit_claim(
        obj.io, [item("u"), item("v")], "u - v", dict(path="x.csv"), "m", frame=requested
    )
    assert check.check.state == expected
    assert env.files == files
    if expected == State.PASS:
        assert check.graph.nodes["u"].frame == left


@pytest.mark.asyncio
async def test_separate_binding_cannot_override_requested_frame():
    files = {"/app/u.csv": raw(8, "A"), "/app/x.csv": raw(8, "B")}
    obj, _ = project(files, "Read u.csv. Write x.csv.")
    check = await audit_claim(
        obj.io, [{**item("u"), "frame": "A"}], "u", dict(path="x.csv"), "m", frame="B"
    )
    assert check.check.state == State.UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["C", "D", "E"])
@pytest.mark.parametrize("conflict", [True, False])
async def test_shared_ancestor_blocks_dependent_repair_only(arm, conflict):
    files = {
        "/app/u.csv": raw(8, "A"),
        "/app/v.csv": raw(2, "B" if conflict else "A"),
        "/app/w.csv": raw(6, "C"),
    }
    obj, env = project(files, "Read u.csv, v.csv and w.csv. Write offset.csv and gauge.csv.", arm)
    plan = dict(
        inputs=[{**item(key), "value": n} for key, n in zip("uvw", [7, 2, 4], strict=True)],
        calculations=[
            dict(key="double", expression="2*u", unit="m"),
            dict(key="offset", expression="double/2 - v", unit="m"),
            dict(key="twice", expression="w*2", unit="m"),
        ],
        outputs=[
            dict(path=name + ".csv", rows=[[key], ["{{" + key + "}}"]])
            for name, key in [("offset", "offset"), ("gauge", "twice")]
        ],
    )
    obj.plan(**plan)
    await obj.first_save()
    before = dict(obj.saved)
    await obj.audit()
    report = obj.report()
    assert report["repairs"] == 1
    assert all(env.files[k] == v for k, v in files.items())
    assert env.files["/app/gauge.csv"].splitlines() == [b"twice", b"12"]
    frames = {c.key: c for c in obj.checks if c.key.startswith("frame/")}
    assert frames["frame/double"].state == frames["frame/twice"].state == State.PASS
    offset = frames["frame/offset"]
    assert offset.outputs == ("/app/offset.csv",) and len(offset.evidence) == 2
    if conflict:
        assert report["changed"] == ["/app/gauge.csv"]
        assert env.files["/app/offset.csv"] == before["/app/offset.csv"]
        assert offset.state == State.UNKNOWN and report["unresolved"]
        assert obj.facts["u"].value == 7
    else:
        assert not report["unresolved"] and offset.state == State.PASS
        assert env.files["/app/offset.csv"].splitlines() == [b"offset", b"6"]


@pytest.mark.asyncio
async def test_alternative_identity_in_a_different_frame_cannot_certify_a_correction():
    files = {"/app/u.csv": raw(8, "A"), "/app/v.csv": raw(8, "B")}
    obj, env = project(files, "Read u.csv and v.csv. Write result.csv.", "E")
    report = await obj.run(
        inputs=[{**item("u"), "value": 7}, {**item("v"), "value": 7}],
        calculations=[dict(key="answer", expression="2*u", unit="m", check="v*2")],
        outputs=[dict(path="result.csv", rows=[["value"], ["{{answer}}"]])],
    )
    assert report["repairs"] == 0
    assert any(c["key"] == "frame/answer" and c["state"] == "UNKNOWN" for c in report["unresolved"])
    assert env.files["/app/result.csv"].splitlines() == [b"value", b"14"]
