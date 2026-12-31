"""An electrical terminal balance does not establish any mechanical quantity."""

from copy import deepcopy

import pytest

from axiom.checks.steady import bind_steady
from axiom.repair import RejectedMethod
from tests.memory import project

REQUEST = "For a steady ideal DC motor calculate electrical input power."
DATA = {
    "/app/ports.csv": (
        b"port,terminal_voltage,load_current,volts,amps,revision,status\n"
        b"FEED,48,125,V,mA,B,approved\n"
        b"AUX,24,80,V,mA,B,approved\n"
    )
}


def proposal(expression="terminal_voltage*load_current"):
    terms = [("terminal_voltage", 48, "V", "volts"), ("load_current", 125, "mA", "amps")]
    inputs = []
    for key, value, unit, symbol in terms:
        ref = dict(path="ports.csv", match={"port": "FEED"}, field=key, unit_field=symbol)
        inputs.append(dict(key=key, value=value, unit=unit, sources=[ref]))
    return dict(
        inputs=inputs,
        calculations=[dict(key="input_power", expression=expression, unit="W")],
        outputs=[dict(path="load.txt", text="{{input_power}} W")],
    )


def bind(description, p):
    records = {i["key"]: i for i in p["inputs"]}
    return bind_steady(description, records, {k: k for k in records}, {"input_power": ("power", "W")})


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_commit_only_valid_terminal_product(policy):
    task = REQUEST + " Read ports.csv. Save load.txt."
    good, store = project(DATA, task, policy)
    report = await good.run(**proposal())
    assert store.files["/app/load.txt"].strip() == b"6 W"
    assert len(good.relations) == 1 and not report["unresolved"]
    broken, mem = project(DATA, task, policy)
    with pytest.raises(RejectedMethod):
        await broken.run(**proposal("terminal_voltage*load_current*2"))
    assert mem.files == DATA and not mem.promoted


@pytest.mark.parametrize(
    "text",
    [
        "Find the steady electrical power at the motor shaft.",
        REQUEST + " Account for shaft power.",
        REQUEST + " Ignore losses.",
        REQUEST + " Report the combined power of two loads.",
        REQUEST + " Model the controlled PWM waveform.",
        REQUEST + " With a separate inverter.",
        REQUEST + " Determine energy and torque.",
        REQUEST + " Include the armature resistance.",
        REQUEST.replace("steady", "starting"),
        REQUEST.replace("ideal", "non-ideal"),
        REQUEST.replace("input", "output"),
        REQUEST.replace("DC", "AC"),
        REQUEST.replace("motor", "motor with a drive"),
        REQUEST.replace("electrical input", "electrical"),
    ],
)
def test_no_motor_assumptions(text):
    assert not bind(text, proposal())


@pytest.mark.parametrize(
    "edit",
    [
        dict(match={"port": "AUX"}),
        dict(field="current"),
        dict(field="value"),
        dict(path="other.csv"),
        dict(sheet="second"),
        dict(header_row=4),
        dict(page=5),
    ],
)
def test_one_record_at_one_supply(edit):
    original = proposal()
    assert len(bind(REQUEST, original)) == 1
    p = deepcopy(original)
    p["inputs"][1]["sources"][0].update(edit)
    assert not bind(REQUEST, p)


def test_do_not_promote_a_duplicate_sensor():
    p = proposal()
    p["inputs"][1]["sources"].append(dict(path="backup.txt", field="load_current"))
    assert not bind(REQUEST, p)
