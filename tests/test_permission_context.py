"""Only an unqualified instruction can relax the linked table digest."""

import pytest

from axiom.action_basis import permits_either

from .test_linked_action import PERMIT_RECORDS, args, flip, table_project


@pytest.mark.parametrize("kind", ["CSV", "TSV"])
@pytest.mark.parametrize(
    ("context", "expected"),
    [
        ("That approval expired before review.", False),
        ("The permission above is void.", False),
        ("The last paragraph has been superseded.", False),
        ("The previous sentence applies only to a draft.", False),
        ("Cancel the preceding permission.", False),
        ("This exception needs written approval.", False),
        ("The authorization only applies after sign-off.", False),
        ("The earlier guidance is obsolete.", False),
        ("The preceding clause is suspended.", False),
        ("Obsolete.", False),
        ("This no longer applies.", False),
        ("Cancel it.", False),
        ("That waiver is provisional.", False),
        ("This concession was rescinded.", False),
        ("Commercial use isn’t allowed.", False),
        ("The final instruction is invalid.", False),
        ("Keep the revision log in a separate workbook.", True),
        ("The drawing supersedes the archived source.", True),
        ("Replace obsolete drawings.", True),
        ("The last drawing is void.", True),
        ("Read the approved governing revision.", True),
        ("Use the design rules for section stiffness.", True),
        ("Use a 15 percent material allowance.", True),
        ("See paragraph 3 of the approved specification.", True),
        ("Read the installation instructions for the valve.", True),
        ("Update the length and verify the saved record.", True),
    ],
)
def test_independent_authority(kind, context, expected):
    grant = PERMIT_RECORDS.format(kind=kind)
    assert permits_either(grant + " " + context, "." + kind.lower()) is expected


@pytest.mark.parametrize("ext", ["csv", "tsv"])
@pytest.mark.parametrize("changed", [True, False])
@pytest.mark.asyncio
async def test_conditional_grant_falls_back_to_exact_copy(ext, changed):
    instruction = PERMIT_RECORDS + " This exception needs a separate approval."
    project, storage, app, service, ref, path = await table_project(ext, instruction)
    preview = await app.preview(**args(7000), basis=ref)
    assert "alternate_sha256" not in preview["basis"]
    if changed:
        storage.files[path] = flip(project.saved[path])
        with pytest.raises(ValueError):
            await app.commit(preview["preview_id"])
        assert not service.writes
    else:
        await app.commit(preview["preview_id"])
        assert len(service.writes) == 1
