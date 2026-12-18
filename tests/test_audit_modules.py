"""#127: the Audit Logs module filter is fed by what the audit table holds.

A hard-coded list in the frontend went stale twice (guggie11/appbase-frontend#89):
Categories and Profile could not be chosen, and two offered modules were never
written. Every generated module would make it stale again.
"""
import uuid

import pytest

from app.core.seed import seed_permissions, seed_roles
from app.models.audit import AuditLog

PASSWORD = "Str0ng@Pass1"
URL = "/api/v1/audit-logs/modules"


async def _login(async_client, create_test_user, create_role, assign_role, test_db, perms):
    await seed_permissions(test_db)
    await seed_roles(test_db)
    role = await create_role(f"audit-modules-{uuid.uuid4().hex[:6]}", permissions=perms)
    email = f"am-{uuid.uuid4().hex[:8]}@example.com"
    user = await create_test_user(email=email, password=PASSWORD)
    await assign_role(user, role)
    res = await async_client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['data']['access_token']}"}


@pytest.mark.asyncio
async def test_lists_each_module_in_the_audit_table_once_and_sorted(
    async_client, test_db, create_test_user, create_role, assign_role
):
    headers = await _login(async_client, create_test_user, create_role, assign_role,
                           test_db, ["audit.read"])
    # A module name no seed or other test writes, so the assertion is about
    # this data and not about whatever else the shared DB holds.
    rare = f"zz-probe-{uuid.uuid4().hex[:6]}"
    for module in (rare, rare, "category-groups"):
        test_db.add(AuditLog(id=uuid.uuid4(), action="create", module=module))
    await test_db.commit()

    res = await async_client.get(URL, headers=headers)

    assert res.status_code == 200, res.text
    modules = res.json()["data"]
    assert modules.count(rare) == 1, "each module appears once"
    assert "category-groups" in modules
    assert "auth" in modules, "the login above wrote an auth entry"
    assert modules == sorted(modules)


@pytest.mark.asyncio
async def test_never_offers_a_module_nothing_was_written_for(
    async_client, test_db, create_test_user, create_role, assign_role
):
    headers = await _login(async_client, create_test_user, create_role, assign_role,
                           test_db, ["audit.read"])
    res = await async_client.get(URL, headers=headers)
    assert res.status_code == 200, res.text
    from sqlalchemy import select

    written = set((await test_db.execute(select(AuditLog.module).distinct())).scalars())
    assert set(res.json()["data"]) == written


@pytest.mark.asyncio
async def test_requires_audit_read(
    async_client, test_db, create_test_user, create_role, assign_role
):
    headers = await _login(async_client, create_test_user, create_role, assign_role,
                           test_db, ["users.read"])
    res = await async_client.get(URL, headers=headers)
    assert res.status_code == 403, res.text
