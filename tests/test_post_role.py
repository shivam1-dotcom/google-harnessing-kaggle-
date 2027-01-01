"""A structural post can be measured independently of an application request."""

import pytest

from axiom.forms import positive_inputs
from axiom.requirements import Contracts

SOURCE = "/app/field.txt"
OUT = "/app/length.txt"


def parse(line):
    return Contracts.parse(
        "Read field.txt. " + line + " Write the result in mm to length.txt as a bare number.", "/app"
    )


@pytest.mark.parametrize(
    "where", ["a", "the", "each", "this", "the steel", "a timber", "the corner", "the vertical"]
)
@pytest.mark.parametrize(
    "role",
    [
        "post stands on a surveyed base.",
        "post starts on the same datum as the gantry.",
        "post carries a vertical load.",
        "post extends above the beam.",
        "post height is known.",
        "post length in the report.",
        "post's cross section.",
        "post’s diameter.",
    ],
)
def test_measurement_is_not_an_application_action(where, role):
    c = parse(
        "Determine " + where + " " + role
        if " in the report" in role or "section." in role or "diameter." in role
        else where.capitalize() + " " + role
    )
    assert c.apps == []
    assert positive_inputs(c)
    assert c.sources == {SOURCE}
    assert set(c.outputs) == {OUT} and c.permit(OUT) == OUT
    with pytest.raises(ValueError):
        c.permit(SOURCE, explicit_update=True)


@pytest.mark.parametrize(
    "action",
    [
        "Post the length to the ticket.",
        "Post height and width in the app.",
        "Post spacing information to the crew.",
        "Please post a site update.",
        "Add the post to the discussion.",
        "Post-install instructions to the site portal.",
        "Confirm the dimensions then post the attachment.",
        "The post starts at the base. Post its height to the log.",
        "Measure the post length and post it in the tracker.",
        "Measure the post length and publish the revision.",
        "Send the post height to the engineer.",
        "Record in the field app the new measurement.",
        "Schedule a meeting to discuss post length.",
        "Upload the post length report.",
        "Reply to the inspector about the post length.",
        "Close the ticket for the post height.",
        "Please post.",
    ],
)
def test_mutations_remain_distinct(action):
    c = parse(action)
    assert c.apps and not positive_inputs(c)
    assert c.sources == {SOURCE}
    with pytest.raises(ValueError):
        c.permit(SOURCE)


@pytest.mark.parametrize("phrase", ["post height", "steel post length", "post’s diameter"])
def test_no_file_creation_or_extra_read_without_authority(phrase):
    c = Contracts.parse(
        f"Read field.txt. Find the {phrase}. Do not write length.txt. Never read closed.txt.", "/app"
    )
    assert not c.apps and OUT not in c.outputs and not positive_inputs(c)
    for f in (OUT, SOURCE, "/app/closed.txt"):
        with pytest.raises(ValueError):
            c.permit(f, explicit_update=True)


@pytest.mark.parametrize("word", ["post", "posts", "measure", "tip"])
def test_files_named_like_actions_are_still_files(word):
    c = Contracts.parse(f"Read {word}.txt. Write length.txt.", "/app")
    assert not c.apps and c.sources == {f"/app/{word}.txt"}
    assert c.permit(OUT) == OUT
