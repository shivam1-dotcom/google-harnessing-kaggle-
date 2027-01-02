"""Distinguish the layout of a note from physical multiplicity."""

import pytest

from tests.test_engineering_terms import geometry

BASE = "A rectangular slab has uniform thickness. Find the plan area and volume."


@pytest.mark.parametrize(
    "wording",
    [
        "Start each record with Tag = identifier.",
        "Use the same headers in both tables.",
        "Give the identifiers in both files.",
        "Begin each record with ID = identifier.",
        "Begin each record with Asset ID = name.",
        "Start each record with Member ID = tag.",
        "Use one row for each ID in source order.",
        "Use a single data row for each Tag in the order of readings.csv.",
    ],
)
def test_record_presentation_does_not_multiply_the_solid(wording):
    assert len(geometry(BASE + " " + wording)) == 2


@pytest.mark.parametrize(
    "qualification",
    [
        "Measure each layer separately.",
        "Take two of each slab.",
        "The projected surface is required.",
        "Each pad has a different thickness.",
        "Find its area and the plan area of the adjoining block.",
        "Deduct each notch.",
        "Do not use the thickness.",
        "The thickness is not uniform.",
        "The section is L-shaped.",
        "Use the opening as well.",
        "Take the plan area of a different slab.",
        "Multiply by the number of slabs.",
        "Use every slab on the floor.",
        "Count both blocks together.",
        "Estimate area after subtracting a corner.",
        "The edges have radiused corners.",
    ],
)
def test_a_physical_or_geometric_qualification_still_blocks_the_shortcut(qualification):
    assert not geometry(BASE + " Begin each record with ID = code. " + qualification)


@pytest.mark.parametrize(
    "extra",
    [
        "An adjacent structure has a rectangular slab. Give the plan area of the roof.",
        "Find the plan area. A rectangular slab beside the pad has uniform thickness.",
        "A rectangular pad with a different footprint borders this structure. Report the building's plan area.",
        "The plan area belongs to the site. The base plate is not rectangular.",
        "There is a rectangular block near this slab. What is the plan area of the slab?",
        "A rectangular plate has uniform thickness. Report the plan area of the bracket.",
        "A rectangular plate and a round disc have constant thickness. Compute plan area and volume.",
    ],
)
def test_nearby_objects_are_not_proof_of_the_requested_footprint(extra):
    assert not geometry(extra)
