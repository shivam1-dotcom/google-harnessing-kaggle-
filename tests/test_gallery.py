"""The measured-data plotting branch is exercised entirely in memory."""

import itertools

import pytest
from PIL import Image

from tests.test_analysis import POP, item
from tools import figures, report


def no_overlap(fig):
    for (a, one), (b, two) in itertools.combinations(fig.written, 2):
        dx = min(one[2], two[2]) - max(one[0], two[0])
        dy = min(one[3], two[3]) - max(one[1], two[1])
        assert dx <= 0 or dy <= 0, (a, b, dx, dy)


def test_zero_observations_never_draws_a_score_or_an_axis(tmp_path):
    data = report.aggregates(POP, [], [])
    assert figures.comparable(data) == (None, [])
    f = figures.no_points(data)
    texts = " ".join(t for t, _ in f.written)
    assert "No comparable" in texts and "MEAN NORMALIZED SCORE" not in texts
    no_overlap(f)
    for make in (figures.cover, figures.architecture, lambda: figures.outcomes(data)):
        no_overlap(make())
    meta = figures.gallery(tmp_path / "figures", data)
    assert meta["sample"] is None and not meta["points"] and meta["metric"] is None
    for location in (tmp_path / "figures").glob("*.png"):
        with Image.open(location) as im:
            assert im.size == (1920, 1080) and im.mode == "RGB"
            im.verify()
    with pytest.raises(FileExistsError):
        figures.gallery(tmp_path / "figures", data)


def test_empty_coverage_explains_only_what_the_records_establish():
    # An empty export cannot tell us which providers, hosts or permissions exist.
    panel = figures.outcomes(report.aggregates(POP, [], []))
    words = " ".join(text for text, _ in panel.written)
    assert "No official attempt appears in the supplied evaluation records." in words
    assert "A missing run has no score." in words
    assert not any(term in words.lower() for term in ("linux", "tool-capable", "unavailable"))
    no_overlap(panel)


def test_in_memory_ties_and_incompatible_run_exclusion():
    rows = [
        item(i, score, name, requests=c, input_total=None, worker_model="unit-test")
        for name, score, c in [("alpha", 0.5, 4), ("beta", 0.5, 4), ("gamma", 0.9, 1)]
        for i in range(12)
    ]
    rows.append(item(20, 1, "other", requests=1))
    agg = report.aggregates(POP, rows, ["alpha", "beta", "gamma", "other"])
    metric, points = figures.comparable(agg)
    assert metric == "requests" and len(points) == 3 and points[0]["id"] == "gamma"
    assert all(p["interval"]["draws"] == 5000 for p in points)
    assert points[1]["dominated_by"] == ["gamma"]
    chart = figures.chart(points, metric)
    no_overlap(chart)
    assert any("2/3" == text for text, _ in chart.written)
    no_overlap(figures.outcomes(agg))
    table = report.table(agg)
    assert "Mean change" in table and "95% paired bootstrap" in table
    assert not any(key in table for key in POP)


def test_single_observation_without_price_and_missing_events():
    rows = [item(1, 0.125, requests=1, repair_count=0, unknown_checks=1)]
    agg = report.aggregates(POP, rows, ["alpha"])
    metric, points = figures.comparable(agg)
    assert metric == "tokens" and len(points) == 1 and points[0]["interval"] is None
    no_overlap(figures.chart(points, metric))
    stats = agg["runs"]["alpha"]["metrics"]
    assert stats["timeouts"]["rate_observed"] is None
    assert stats["repair_count"]["rate_observed"] == 0
    assert stats["unknown_checks"]["rate_observed"] == 1


def test_denominators_are_checked():
    agg = report.aggregates(POP, [], [])
    agg["empty"]["unmeasured_attempts"] = 1
    with pytest.raises(ValueError, match="reconcile"):
        figures.outcomes(agg)
