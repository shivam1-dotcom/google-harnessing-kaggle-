"""Revoked record-ending permissions must not authorize a changed table."""

import pytest

from .test_linked_action import PERMIT_RECORDS, args, flip, table_project


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", ["csv", "tsv"])
@pytest.mark.parametrize(
    "instruction",
    [
        "Don't apply the next rule. " + PERMIT_RECORDS,
        "Don’t follow this instruction. " + PERMIT_RECORDS,
        "Obsolete rule. " + PERMIT_RECORDS,
        PERMIT_RECORDS + " That permission is revoked.",
        PERMIT_RECORDS + " The preceding rule has been withdrawn.",
    ],
)
async def test_revoked_permission_requires_original_bytes(ext, instruction):
    project, storage, app, service, ref, path = await table_project(ext, instruction)
    preview = await app.preview(**args(7000), basis=ref)
    storage.files[path] = flip(project.saved[path])
    with pytest.raises(ValueError):
        await app.commit(preview["preview_id"])
    assert not service.writes
    assert "alternate_sha256" not in preview["basis"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", ["csv", "tsv"])
async def test_superseded_drawing_does_not_revoke_table_permission(ext):
    instruction = "Replace the superseded drawing. " + PERMIT_RECORDS
    project, storage, app, service, ref, path = await table_project(ext, instruction)
    preview = await app.preview(**args(7000), basis=ref)
    storage.files[path] = flip(project.saved[path])
    await app.commit(preview["preview_id"])
    assert len(service.writes) == 1
