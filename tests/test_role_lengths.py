"""Role names must fit their columns (#109).

SQLite ignores VARCHAR length, so a 150-character name passed every test
while PostgreSQL raised StringDataRightTruncation and answered 500. These
assert what would reach the column, plus the request contract.
"""
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.api.v1.roles import service
from app.models.rbac import Role
from app.schemas.role import CreateRoleRequest, UpdateRoleRequest
from tests.test_role_duplicate import _admin_headers

NAME_MAX = Role.__table__.c.name.type.length
SLUG_MAX = Role.__table__.c.slug.type.length


def test_create_rejects_a_name_longer_than_the_column():
    with pytest.raises(ValidationError):
        CreateRoleRequest(name="r" * (NAME_MAX + 1))
    assert CreateRoleRequest(name="r" * NAME_MAX).name


def test_update_rejects_a_name_longer_than_the_column():
    with pytest.raises(ValidationError):
        UpdateRoleRequest(name="r" * (NAME_MAX + 1))


def test_create_rejects_an_empty_name():
    """An empty name slugifies to "" and would collide on the unique slug."""
    with pytest.raises(ValidationError):
        CreateRoleRequest(name="")


@pytest.mark.asyncio
async def test_slug_from_a_name_at_the_limit_fits_and_has_no_trailing_hyphen(test_db):
    # Character 100 is a space: a naive cut would leave "...-".
    name = "a" * 99 + " b"
    role = await service.create_role(test_db, name=name[:NAME_MAX])
    assert len(role.slug) <= SLUG_MAX
    assert not role.slug.endswith("-")


@pytest.mark.asyncio
async def test_update_and_duplicate_keep_the_slug_within_the_column(test_db):
    role = await service.create_role(test_db, name="Short")
    updated = await service.update_role(test_db, role.id, name="u" * NAME_MAX)
    assert len(updated.slug) <= SLUG_MAX

    copy = await service.duplicate_role(test_db, role.id, name="d" * NAME_MAX)
    assert len(copy.slug) <= SLUG_MAX


@pytest.mark.asyncio
async def test_overlong_names_are_422_on_every_write_endpoint(
    async_client, test_db, create_test_user, assign_role
):
    headers, super_admin = await _admin_headers(
        async_client, test_db, create_test_user, assign_role, "role-len@example.com"
    )
    too_long = "x" * (NAME_MAX + 1)

    created = await async_client.post(
        "/api/v1/roles/", json={"name": too_long}, headers=headers
    )
    assert created.status_code == 422, created.text

    ok = await async_client.post(
        "/api/v1/roles/", json={"name": "Length Probe"}, headers=headers
    )
    role_id = ok.json()["data"]["id"]
    updated = await async_client.put(
        f"/api/v1/roles/{role_id}", json={"name": too_long}, headers=headers
    )
    assert updated.status_code == 422, updated.text

    duplicated = await async_client.post(
        f"/api/v1/roles/{super_admin.id}/duplicate", json={"name": too_long},
        headers=headers,
    )
    assert duplicated.status_code == 422, duplicated.text

    # Nothing half-written was left behind by the refused requests.
    names = (await test_db.execute(select(Role.name))).scalars().all()
    assert too_long not in names


@pytest.mark.asyncio
async def test_a_name_that_grows_when_lowercased_still_fits_the_slug(test_db):
    """#109 review: "İ".lower() is two code points ("i" + U+0307), so a
    100-character name became a 199-character slug. Bounding the name is not
    enough; the slug itself is bounded."""
    name = "\u0130" * NAME_MAX
    assert len(name.lower()) > NAME_MAX  # the premise: lower() can grow

    role = await service.create_role(test_db, name=name)
    assert len(role.slug) <= SLUG_MAX
    assert not role.slug.endswith("-")

    copy = await service.duplicate_role(test_db, role.id, name="x" + "\u0130" * (NAME_MAX - 1))
    assert len(copy.slug) <= SLUG_MAX
