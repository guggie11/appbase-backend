"""#114: a lost audit entry is logged, never swallowed -- outside Categories.

Every write below is already committed when its audit entry is written, so
the response must stay 2xx (a 500 would make a client retry a create that
happened). But the failure must reach the log with enough to find the change;
`contextlib.suppress(Exception)` made it vanish without a trace.

Each case goes through the real HTTP endpoint, so the test fails if a router
keeps its own private, swallowing audit call.
"""
import inspect
import io
import uuid

import pytest
from sqlalchemy import func, select

from app.core.seed import seed_permissions, seed_roles

PASSWORD = "Str0ng@Pass1"
API = "/api/v1"


async def _admin(async_client, test_db, create_test_user, create_role, assign_role, tag):
    await seed_permissions(test_db)
    await seed_roles(test_db)
    role = await create_role("super-admin")
    email = f"audit114-{tag}-{uuid.uuid4().hex[:6]}@example.com"
    user = await create_test_user(email=email, password=PASSWORD)
    await assign_role(user, role)
    res = await async_client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    headers = {
        "Authorization": f"Bearer {res.json()['data']['access_token']}",
        "X-CSRF-Token": res.cookies.get("csrf_token", ""),
    }
    return headers, user


async def _target_user(create_test_user):
    return await create_test_user(email=f"target-{uuid.uuid4().hex[:8]}@example.com")


async def _role(async_client, headers):
    res = await async_client.post(f"{API}/roles/", json={"name": f"R {uuid.uuid4().hex[:8]}"},
                                  headers=headers)
    assert res.status_code in (200, 201), res.text
    return res.json()["data"]["id"]


async def _menu(async_client, headers):
    res = await async_client.post(f"{API}/menus/", json={"label": f"M {uuid.uuid4().hex[:6]}"},
                                  headers=headers)
    assert res.status_code in (200, 201), res.text
    return res.json()["data"]["id"]


# Each case: (module, action, a coroutine that performs the write once the
# admin exists). Setup writes happen BEFORE the failure is injected.
async def users_create(c, h, mk):
    return lambda: c.post(f"{API}/users/", json={"name": "New", "email": f"n-{uuid.uuid4().hex[:8]}@example.com"}, headers=h)


async def users_update(c, h, mk):
    u = await mk()
    return lambda: c.put(f"{API}/users/{u.id}", json={"name": "Renamed"}, headers=h)


async def users_delete(c, h, mk):
    u = await mk()
    return lambda: c.delete(f"{API}/users/{u.id}", headers=h)


async def users_status(c, h, mk):
    u = await mk()
    return lambda: c.patch(f"{API}/users/{u.id}/status", json={"status": "inactive"}, headers=h)


async def users_bulk_status(c, h, mk):
    u = await mk()
    return lambda: c.post(f"{API}/users/bulk/status", json={"user_ids": [str(u.id)], "status": "inactive"}, headers=h)


async def users_bulk_roles(c, h, mk):
    u = await mk()
    rid = await _role(c, h)
    return lambda: c.post(f"{API}/users/bulk/roles", json={"user_ids": [str(u.id)], "role_ids": [rid], "action": "add"}, headers=h)


async def users_import(c, h, mk):
    csv = f"name,email\nImported,imp-{uuid.uuid4().hex[:8]}@example.com\n".encode()
    return lambda: c.post(f"{API}/users/import", files={"file": ("u.csv", io.BytesIO(csv), "text/csv")}, headers=h)


async def roles_create(c, h, mk):
    return lambda: c.post(f"{API}/roles/", json={"name": f"Role {uuid.uuid4().hex[:8]}"}, headers=h)


async def roles_update(c, h, mk):
    rid = await _role(c, h)
    return lambda: c.put(f"{API}/roles/{rid}", json={"name": f"Upd {uuid.uuid4().hex[:8]}"}, headers=h)


async def roles_duplicate(c, h, mk):
    rid = await _role(c, h)
    return lambda: c.post(f"{API}/roles/{rid}/duplicate", json={"name": f"Dup {uuid.uuid4().hex[:8]}"}, headers=h)


async def roles_delete(c, h, mk):
    rid = await _role(c, h)
    return lambda: c.delete(f"{API}/roles/{rid}", headers=h)


async def menus_create(c, h, mk):
    return lambda: c.post(f"{API}/menus/", json={"label": "Probe"}, headers=h)


async def menus_update(c, h, mk):
    mid = await _menu(c, h)
    return lambda: c.put(f"{API}/menus/{mid}", json={"label": "Renamed"}, headers=h)


async def menus_delete(c, h, mk):
    mid = await _menu(c, h)
    return lambda: c.delete(f"{API}/menus/{mid}", headers=h)


async def menus_reorder(c, h, mk):
    a, b = await _menu(c, h), await _menu(c, h)
    # The full root sibling set is required; read it back and reverse it.
    tree = await c.get(f"{API}/menus/", headers=h)
    ids = [m["id"] for m in tree.json()["data"] if m.get("parent_id") is None]
    assert a in ids and b in ids
    return lambda: c.put(f"{API}/menus/reorder", json={"parent_id": None, "menu_ids": ids[::-1]}, headers=h)


async def auth_login(c, h, mk):
    email = f"login-{uuid.uuid4().hex[:8]}@example.com"
    await mk(email=email, password=PASSWORD)
    return lambda: c.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})


CASES = [
    ("users", "create", users_create),
    ("users", "update", users_update),
    ("users", "delete", users_delete),
    ("users", "status_change", users_status),
    ("users", "update", users_bulk_status),
    ("users", "update", users_bulk_roles),
    ("users", "create", users_import),
    ("roles", "create", roles_create),
    ("roles", "update", roles_update),
    ("roles", "create", roles_duplicate),
    ("roles", "delete", roles_delete),
    ("menus", "create", menus_create),
    ("menus", "update", menus_update),
    ("menus", "delete", menus_delete),
    ("menus", "reorder", menus_reorder),
    ("auth", "login", auth_login),
]
IDS = [c[2].__name__ for c in CASES]
# The table each write changes. A lost audit rolls the session back, so the
# write must be committed BEFORE the audit; checked from a separate session.
WRITES = {
    "users_create": "users", "users_update": "users", "users_delete": "users",
    "users_status": "users", "users_bulk_status": "users", "users_bulk_roles": "user_roles",
    "users_import": "users", "roles_create": "roles", "roles_update": "roles",
    "roles_duplicate": "roles", "roles_delete": "roles", "menus_create": "menus",
    "menus_update": "menus", "menus_delete": "menus", "menus_reorder": "menus",
    "auth_login": "refresh_tokens",
}


async def _committed(table):
    """Every committed row of `table`, as seen by another connection."""
    from sqlalchemy import text

    from tests.conftest import TestSessionLocal

    async with TestSessionLocal() as other:
        rows = (await other.execute(text(f"SELECT * FROM {table}"))).all()
    return sorted(repr(tuple(r)) for r in rows)
ROUTERS = [
    "app.api.v1.users.router",
    "app.api.v1.roles.router",
    "app.api.v1.menus.router",
    "app.api.v1.auth.router",
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "action", "case"), CASES, ids=IDS)
async def test_a_lost_audit_entry_is_logged_and_the_write_stands(
    async_client, test_db, create_test_user, create_role, assign_role,
    monkeypatch, caplog, module, action, case,
):
    headers, _ = await _admin(async_client, test_db, create_test_user, create_role,
                              assign_role, case.__name__)

    async def mk(**kw):
        if kw:
            return await create_test_user(**kw)
        return await _target_user(create_test_user)

    send = await case(async_client, headers, mk)

    import importlib

    import app.core.audit as audit

    async def audit_down(db, **kwargs):
        raise RuntimeError("audit backend down")

    # The audit write fails wherever it is called from: the helper, and any
    # router that imported log_action by name (which is how #114 hid it).
    monkeypatch.setattr(audit, "log_action", audit_down)
    for name in ROUTERS:
        monkeypatch.setattr(importlib.import_module(name), "log_action", audit_down,
                            raising=False)
    caplog.set_level("ERROR")

    table = WRITES[case.__name__]
    before = await _committed(table)
    res = await send()

    assert 200 <= res.status_code < 300, res.text
    # The write itself survived the audit's rollback -- not just the 2xx.
    assert await _committed(table) != before, f"{case.__name__}: 2xx but nothing committed"
    lost = [r.getMessage() for r in caplog.records
            if r.levelname == "ERROR" and "audit entry lost" in r.getMessage()]
    assert lost, f"{case.__name__}: the lost audit entry left no log record"
    assert any(f"module={module}" in m and f"action={action}" in m for m in lost), lost


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "action", "case"), CASES, ids=IDS)
async def test_a_successful_write_still_commits_its_audit_row(
    async_client, test_db, create_test_user, create_role, assign_role,
    module, action, case,
):
    from app.models.audit import AuditLog
    from tests.conftest import TestSessionLocal

    headers, _ = await _admin(async_client, test_db, create_test_user, create_role,
                              assign_role, f"ok-{case.__name__}")

    async def mk(**kw):
        if kw:
            return await create_test_user(**kw)
        return await _target_user(create_test_user)

    send = await case(async_client, headers, mk)

    async def count():
        # A separate session: an uncommitted row is visible only to its own.
        async with TestSessionLocal() as other:
            return (await other.execute(
                select(func.count()).select_from(AuditLog)
                .where(AuditLog.module == module, AuditLog.action == action)
            )).scalar_one()

    before = await count()
    res = await send()
    assert 200 <= res.status_code < 300, res.text
    assert await count() == before + 1


@pytest.mark.parametrize("module", ROUTERS)
def test_no_router_writes_its_audit_entry_by_hand(module):
    """An audit call outside audit_after_commit is how #114 began."""
    import importlib

    source = inspect.getsource(importlib.import_module(module))
    assert "log_action(" not in source, f"{module} calls log_action directly"


@pytest.mark.parametrize("module", ROUTERS)
def test_no_audit_call_sits_inside_a_suppress_block(module):
    """`with suppress(Exception)` around the audit is the shape #114 removed.
    audit_after_commit never raises, so wrapping it changes nothing today --
    and silently swallows whatever it is replaced with tomorrow."""
    import ast
    import importlib

    tree = ast.parse(inspect.getsource(importlib.import_module(module)))
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        suppressing = any("suppress" in ast.unparse(item.context_expr) for item in node.items)
        body = "\n".join(ast.unparse(stmt) for stmt in node.body)
        assert not (suppressing and "audit" in body), (
            f"{module}: audit inside suppress at line {node.lineno}"
        )
