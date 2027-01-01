"""Exercise source retention and the qualified numeric destination at the write boundary."""

import pytest

from tests.test_numeric_delivery import DATA, IN, OUT, session


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "BCDE")
@pytest.mark.parametrize("opening", ["Read", "Open", "Consult", "Inspect", "Examine", "Refer to"])
@pytest.mark.parametrize("action", ["Write", "Store"])
async def test_input_cannot_be_replaced_by_a_new_result(monkeypatch, policy, opening, action):
    before = f"{opening} device.txt. "
    last = f"{action} the distance in mm to device.txt as a bare number."
    async with session(monkeypatch, last, policy, start=before) as (w, m):
        with pytest.raises(ValueError, match="protected"):
            await w.dispatch("write_file", dict(path=IN, content="18\n"))
        assert m.files.get(IN) == DATA[IN] and not w.io.written
        assert not m.promoted and not any(k == "write" for k, _ in m.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("action", ["Report", "Enter", "Record", "Store", "Write", "Save", "Put"])
async def test_early_format_is_checked_before_any_stage(monkeypatch, policy, action):
    last = f"{action} the distance in mm as a number without units in travel.txt rounded to 2 decimal places."
    async with session(monkeypatch, last, policy) as (w, m):
        assert OUT in w.contracts.outputs and IN in w.contracts.sources
        with pytest.raises(ValueError, match="numeric line"):
            await w.dispatch("write_file", dict(path=OUT, content="18 mm\n"))
        assert not m.promoted and OUT not in m.files and not w.io.written
        assert not any(k == "write" for k, _ in m.requests)
        await w.dispatch("write_file", dict(path=OUT, content="18.00\n"))
        assert m.files[OUT] == b"18.00\n"
        assert [k for _, k, _ in m.promoted] == [OUT] and m.files[IN] == DATA[IN]
