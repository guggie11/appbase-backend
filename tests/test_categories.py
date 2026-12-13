"""Category Management: generic reference data for other features.

The rules below are the ones that quietly rot a reference table: a code that
can be edited after other tables point at it, a deprecated value that still
shows up in pickers, a parent from a different group, a cycle.
"""
import uuid

import pytest
from sqlalchemy import select

from app.api.v1.categories import service
from app.core.exceptions import AppException
from app.models.category import Category, CategoryGroup
from app.schemas.category import (
    CreateCategoryGroupRequest,
    CreateCategoryRequest,
    UpdateCategoryGroupRequest,
    UpdateCategoryRequest,
)


async def _group(db, code="order-status", name="Order Status", is_system=False):
    group = CategoryGroup(
        id=uuid.uuid4(), code=code, name=name, is_system=is_system, is_active=True
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    return group


async def _item(db, group, code, name=None, parent_id=None):
    row = Category(
        id=uuid.uuid4(),
        group_id=group.id,
        parent_id=parent_id,
        code=code,
        name=name or code.title(),
        status="active",
        order_index=0,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_group_code_must_be_unique(test_db):
    await service.create_group(
        test_db, CreateCategoryGroupRequest(name="Order Status", code="order-status")
    )
    with pytest.raises(AppException):
        await service.create_group(
            test_db, CreateCategoryGroupRequest(name="Another", code="order-status")
        )


@pytest.mark.asyncio
async def test_group_code_is_derived_from_the_name_when_omitted(test_db):
    group = await service.create_group(
        test_db, CreateCategoryGroupRequest(name="Document Type")
    )
    assert group.code == "document-type"


@pytest.mark.asyncio
async def test_group_code_cannot_be_changed(test_db):
    """Other tables reference the code; editing it breaks them silently.

    The payload carries a `code` the schema does not define, so this fails
    unless the service itself ignores it — not merely because the schema
    happens to drop the field today.
    """
    group = await service.create_group(
        test_db, CreateCategoryGroupRequest(name="Priority", code="priority")
    )
    payload = UpdateCategoryGroupRequest(name="Priority Level")
    object.__setattr__(payload, "code", "something-else")
    await service.update_group(test_db, group.id, payload)
    refreshed = (
        await test_db.execute(
            select(CategoryGroup).where(CategoryGroup.id == group.id)
        )
    ).scalar_one()
    assert refreshed.code == "priority"
    assert refreshed.name == "Priority Level"


@pytest.mark.asyncio
async def test_system_group_cannot_be_deleted(test_db):
    """Locked in the backend, not merely hidden in the UI."""
    group = await _group(test_db, code="sys-group", name="System", is_system=True)
    with pytest.raises(AppException) as exc:
        await service.delete_group(test_db, group.id)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_group_with_categories_cannot_be_deleted(test_db):
    group = await _group(test_db, code="has-items")
    await _item(test_db, group, "draft")
    with pytest.raises(AppException) as exc:
        await service.delete_group(test_db, group.id)
    assert exc.value.status_code in (400, 409)


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_code_is_unique_within_a_group_only(test_db):
    """Two groups may both have a "draft"; one group may not have two."""
    a = await _group(test_db, code="group-a")
    b = await _group(test_db, code="group-b")

    await service.create_category(
        test_db, CreateCategoryRequest(group_id=a.id, name="Draft", code="draft")
    )
    # Same code, different group — allowed.
    await service.create_category(
        test_db, CreateCategoryRequest(group_id=b.id, name="Draft", code="draft")
    )
    # Same code, same group — refused.
    with pytest.raises(AppException):
        await service.create_category(
            test_db, CreateCategoryRequest(group_id=a.id, name="Draft 2", code="draft")
        )


@pytest.mark.asyncio
async def test_category_code_cannot_be_changed(test_db):
    group = await _group(test_db, code="immutable-code")
    row = await _item(test_db, group, "pending")
    await service.update_category(
        test_db, row.id, UpdateCategoryRequest(name="Pending Review")
    )
    refreshed = (
        await test_db.execute(select(Category).where(Category.id == row.id))
    ).scalar_one()
    assert refreshed.code == "pending"
    assert refreshed.name == "Pending Review"


@pytest.mark.asyncio
async def test_parent_must_be_in_the_same_group(test_db):
    """A tree spanning groups is not a tree anyone can reason about."""
    a = await _group(test_db, code="tree-a")
    b = await _group(test_db, code="tree-b")
    outsider = await _item(test_db, b, "outsider")

    with pytest.raises(AppException):
        await service.create_category(
            test_db,
            CreateCategoryRequest(
                group_id=a.id, name="Child", code="child", parent_id=outsider.id
            ),
        )


@pytest.mark.asyncio
async def test_category_cannot_be_its_own_parent(test_db):
    group = await _group(test_db, code="self-parent")
    row = await _item(test_db, group, "node")
    with pytest.raises(AppException):
        await service.update_category(
            test_db, row.id, UpdateCategoryRequest(parent_id=row.id)
        )


@pytest.mark.asyncio
async def test_a_cycle_is_refused(test_db):
    """A -> B -> A would make the tree infinite."""
    group = await _group(test_db, code="cycle")
    a = await _item(test_db, group, "a")
    b = await _item(test_db, group, "b", parent_id=a.id)

    with pytest.raises(AppException):
        await service.update_category(
            test_db, a.id, UpdateCategoryRequest(parent_id=b.id)
        )


@pytest.mark.asyncio
async def test_depth_is_not_capped(test_db):
    """Nesting is free; an arbitrary limit belongs to a product, not here."""
    group = await _group(test_db, code="deep")
    parent = None
    for level in range(6):
        parent = await service.create_category(
            test_db,
            CreateCategoryRequest(
                group_id=group.id,
                name=f"Level {level}",
                code=f"level-{level}",
                parent_id=parent.id if parent else None,
            ),
        )
    assert parent is not None


# ---------------------------------------------------------------------------
# Deprecate / restore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deprecate_requires_a_reason(test_db):
    """"Why was this switched off" is the first question six months later."""
    group = await _group(test_db, code="dep-reason")
    row = await _item(test_db, group, "legacy")
    with pytest.raises((AppException, ValueError)):
        await service.deprecate_category(test_db, row.id, reason="")


@pytest.mark.asyncio
async def test_deprecate_keeps_the_row_and_records_why(test_db):
    group = await _group(test_db, code="dep-keep")
    row = await _item(test_db, group, "old")
    await service.deprecate_category(test_db, row.id, reason="replaced by 'new'")

    refreshed = (
        await test_db.execute(select(Category).where(Category.id == row.id))
    ).scalar_one()
    assert refreshed.status == "deprecated"
    assert refreshed.deprecated_reason == "replaced by 'new'"


@pytest.mark.asyncio
async def test_deprecated_items_are_hidden_from_other_features(test_db):
    """by-group feeds pickers elsewhere; a deprecated value must not appear."""
    group = await _group(test_db, code="picker")
    keep = await _item(test_db, group, "keep")
    drop = await _item(test_db, group, "drop")
    await service.deprecate_category(test_db, drop.id, reason="no longer used")

    visible = await service.list_by_group_code(test_db, "picker")
    codes = {c.code for c in visible}
    assert keep.code in codes
    assert drop.code not in codes


@pytest.mark.asyncio
async def test_deprecated_items_still_appear_in_management(test_db):
    """Hidden from pickers, not from the admin who has to manage them."""
    group = await _group(test_db, code="mgmt")
    row = await _item(test_db, group, "gone")
    await service.deprecate_category(test_db, row.id, reason="superseded")

    tree = await service.get_group_tree(test_db, group.id)
    assert any(node.id == row.id for node in tree)


@pytest.mark.asyncio
async def test_restore_brings_it_back(test_db):
    group = await _group(test_db, code="restore")
    row = await _item(test_db, group, "back")
    await service.deprecate_category(test_db, row.id, reason="temporary")
    await service.restore_category(test_db, row.id)

    refreshed = (
        await test_db.execute(select(Category).where(Category.id == row.id))
    ).scalar_one()
    assert refreshed.status == "active"
    assert refreshed.deprecated_reason is None


@pytest.mark.asyncio
async def test_system_category_cannot_be_deleted_but_can_be_deprecated(test_db):
    group = await _group(test_db, code="sys-item")
    row = await _item(test_db, group, "builtin")
    row.is_system = True
    await test_db.commit()

    with pytest.raises(AppException) as exc:
        await service.delete_category(test_db, row.id)
    assert exc.value.status_code == 403

    await service.deprecate_category(test_db, row.id, reason="retired")
    refreshed = (
        await test_db.execute(select(Category).where(Category.id == row.id))
    ).scalar_one()
    assert refreshed.status == "deprecated"


@pytest.mark.asyncio
async def test_category_with_children_cannot_be_deleted(test_db):
    group = await _group(test_db, code="has-children")
    parent = await _item(test_db, group, "parent")
    await _item(test_db, group, "child", parent_id=parent.id)

    with pytest.raises(AppException):
        await service.delete_category(test_db, parent.id)


# ---------------------------------------------------------------------------
# The template ships empty
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seeding_creates_no_groups(test_db):
    """Appbase is a template: the vocabulary belongs to the project using it.

    The suite shares a database, so count the delta rather than expecting an
    empty table — other tests create groups of their own.
    """
    from app.core.seed import seed_permissions, seed_roles, seed_settings

    before = len((await test_db.execute(select(CategoryGroup))).scalars().all())

    await seed_permissions(test_db)
    await seed_roles(test_db)
    await seed_settings(test_db)

    after = len((await test_db.execute(select(CategoryGroup))).scalars().all())
    assert after == before, f"seeding added {after - before} group(s)"


# ---------------------------------------------------------------------------
# Field length (#103): SQLite ignores VARCHAR length, PostgreSQL raises -> 500.
# These assert the value that would reach the column, not that SQLite took it.
# ---------------------------------------------------------------------------

CODE_MAX = Category.__table__.c.code.type.length


@pytest.mark.asyncio
async def test_code_derived_from_a_long_name_fits_the_column(test_db):
    group = await _group(test_db, code="long-name")
    item = await service.create_category(
        test_db, CreateCategoryRequest(group_id=group.id, name="a" * 150)
    )
    assert len(item.code) <= CODE_MAX


@pytest.mark.asyncio
async def test_truncated_code_does_not_end_with_a_hyphen(test_db):
    group = await _group(test_db, code="cut-hyphen")
    # Character 100 is the space between words: a naive cut leaves "...-".
    name = "a" * 99 + " " + "b" * 50
    item = await service.create_category(
        test_db, CreateCategoryRequest(group_id=group.id, name=name)
    )
    assert not item.code.endswith("-")


@pytest.mark.asyncio
async def test_group_code_derived_from_a_long_name_fits_the_column(test_db):
    group = await service.create_group(
        test_db, CreateCategoryGroupRequest(name="g" * 100)
    )
    assert len(group.code) <= CategoryGroup.__table__.c.code.type.length


@pytest.mark.parametrize(
    "model, field",
    [(Category, "icon"), (Category, "color"), (CategoryGroup, "icon"), (CategoryGroup, "color")],
)
def test_request_schemas_reject_values_longer_than_the_column(model, field):
    """Every free-text field must be bounded by its column, or Postgres 500s."""
    from pydantic import ValidationError

    limit = model.__table__.c[field].type.length
    too_long = "x" * (limit + 1)
    if model is Category:
        with pytest.raises(ValidationError):
            CreateCategoryRequest(group_id=uuid.uuid4(), name="n", **{field: too_long})
        with pytest.raises(ValidationError):
            UpdateCategoryRequest(**{field: too_long})
    else:
        with pytest.raises(ValidationError):
            CreateCategoryGroupRequest(name="n", **{field: too_long})
        with pytest.raises(ValidationError):
            UpdateCategoryGroupRequest(**{field: too_long})


# ---------------------------------------------------------------------------
# Clearing fields (#104): "sent as null" must differ from "not sent".
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sending_parent_id_null_moves_the_item_to_the_root(test_db):
    group = await _group(test_db, code="to-root")
    parent = await _item(test_db, group, "parent")
    child = await _item(test_db, group, "child", parent_id=parent.id)

    moved = await service.update_category(
        test_db, child.id, UpdateCategoryRequest(parent_id=None)
    )
    assert moved.parent_id is None


@pytest.mark.asyncio
async def test_omitting_parent_id_leaves_it_unchanged(test_db):
    group = await _group(test_db, code="keep-parent")
    parent = await _item(test_db, group, "parent")
    child = await _item(test_db, group, "child", parent_id=parent.id)

    renamed = await service.update_category(
        test_db, child.id, UpdateCategoryRequest(name="Renamed")
    )
    assert renamed.parent_id == parent.id


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["description", "icon", "color"])
async def test_optional_category_fields_can_be_cleared(test_db, field):
    group = await _group(test_db, code=f"clear-item-{field}")
    item = await _item(test_db, group, "item")
    filled = await service.update_category(
        test_db, item.id, UpdateCategoryRequest(**{field: "x"})
    )
    assert getattr(filled, field) == "x"  # else "cleared" proves nothing

    cleared = await service.update_category(
        test_db, item.id, UpdateCategoryRequest(**{field: None})
    )
    assert getattr(cleared, field) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["description", "icon", "color"])
async def test_optional_group_fields_can_be_cleared(test_db, field):
    group = await _group(test_db, code=f"clear-group-{field}")
    filled = await service.update_group(
        test_db, group.id, UpdateCategoryGroupRequest(**{field: "x"})
    )
    assert getattr(filled, field) == "x"  # else "cleared" proves nothing

    cleared = await service.update_group(
        test_db, group.id, UpdateCategoryGroupRequest(**{field: None})
    )
    assert getattr(cleared, field) is None


@pytest.mark.asyncio
async def test_null_for_a_required_field_is_ignored_not_a_500(test_db):
    """name/order_index/is_active are NOT NULL: a null must not reach the column."""
    group = await _group(test_db, code="null-required")
    item = await _item(test_db, group, "item", name="Keep Me")

    row = await service.update_category(
        test_db, item.id, UpdateCategoryRequest(name=None, order_index=None)
    )
    assert row.name == "Keep Me"
    assert row.order_index == 0

    g = await service.update_group(
        test_db, group.id, UpdateCategoryGroupRequest(name=None, is_active=None)
    )
    assert g.name and g.is_active is True


@pytest.mark.asyncio
async def test_fields_not_sent_are_left_alone(test_db):
    """The other half of #104: clearing must not spread to omitted fields."""
    group = await _group(test_db, code="untouched")
    await service.update_group(
        test_db, group.id,
        UpdateCategoryGroupRequest(description="d", icon="i", color="c"),
    )
    item = await _item(test_db, group, "item")
    await service.update_category(
        test_db, item.id, UpdateCategoryRequest(description="d", icon="i", color="c")
    )

    g = await service.update_group(test_db, group.id, UpdateCategoryGroupRequest(name="G"))
    row = await service.update_category(test_db, item.id, UpdateCategoryRequest(name="R"))

    assert (g.description, g.icon, g.color) == ("d", "i", "c")
    assert (row.description, row.icon, row.color) == ("d", "i", "c")


# ---------------------------------------------------------------------------
# Inactive group (#105): switching a group off must empty every picker.
# An empty list, not a 404: a 404 would break the form of the feature that
# uses it, while an empty picker just offers nothing.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inactive_group_offers_nothing_to_pickers(test_db):
    group = await _group(test_db, code="switched-off")
    await _item(test_db, group, "one")
    await _item(test_db, group, "two")
    assert len(await service.list_by_group_code(test_db, "switched-off")) == 2

    await service.update_group(
        test_db, group.id, UpdateCategoryGroupRequest(is_active=False)
    )
    assert await service.list_by_group_code(test_db, "switched-off") == []


@pytest.mark.asyncio
async def test_reactivated_group_offers_its_items_again(test_db):
    group = await _group(test_db, code="switched-back")
    await _item(test_db, group, "one")
    await service.update_group(test_db, group.id, UpdateCategoryGroupRequest(is_active=False))
    await service.update_group(test_db, group.id, UpdateCategoryGroupRequest(is_active=True))

    assert [c.code for c in await service.list_by_group_code(test_db, "switched-back")] == ["one"]


@pytest.mark.asyncio
async def test_unknown_group_code_is_still_not_found(test_db):
    """A typo in a feature's group code must stay loud, not become an empty picker."""
    with pytest.raises(AppException) as exc:
        await service.list_by_group_code(test_db, "no-such-group")
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_inactive_group_items_stay_visible_to_admins(test_db):
    """Switching a group off hides it from pickers, not from the management tree."""
    group = await _group(test_db, code="admin-still-sees")
    await _item(test_db, group, "kept")
    await service.update_group(test_db, group.id, UpdateCategoryGroupRequest(is_active=False))

    tree = await service.get_group_tree(test_db, group.id)
    assert [c.code for c in tree] == ["kept"]


# ---------------------------------------------------------------------------
# Deprecation and the tree (#106). Read-time rule, no cascade write: an item
# reaches a picker only if it and every ancestor are active. Restoring the
# parent then brings its children back with their own status intact.
# ---------------------------------------------------------------------------


async def _picker_codes(db, group_code):
    return sorted(c.code for c in await service.list_by_group_code(db, group_code))


@pytest.mark.asyncio
async def test_children_of_a_deprecated_parent_leave_the_picker(test_db):
    group = await _group(test_db, code="dep-tree")
    parent = await _item(test_db, group, "parent")
    child = await _item(test_db, group, "child", parent_id=parent.id)
    await _item(test_db, group, "grandchild", parent_id=child.id)
    await _item(test_db, group, "sibling")

    await service.deprecate_category(test_db, parent.id, "retired")

    assert await _picker_codes(test_db, "dep-tree") == ["sibling"]


@pytest.mark.asyncio
async def test_restoring_the_parent_brings_its_children_back(test_db):
    group = await _group(test_db, code="dep-back")
    parent = await _item(test_db, group, "parent")
    await _item(test_db, group, "child", parent_id=parent.id)

    await service.deprecate_category(test_db, parent.id, "retired")
    await service.restore_category(test_db, parent.id)

    assert await _picker_codes(test_db, "dep-back") == ["child", "parent"]


@pytest.mark.asyncio
async def test_a_child_deprecated_on_its_own_stays_deprecated(test_db):
    """Its own reason must survive the parent's deprecate/restore round trip."""
    group = await _group(test_db, code="dep-own")
    parent = await _item(test_db, group, "parent")
    child = await _item(test_db, group, "child", parent_id=parent.id)
    await service.deprecate_category(test_db, child.id, "own reason")

    await service.deprecate_category(test_db, parent.id, "parent reason")
    await service.restore_category(test_db, parent.id)

    row = await service.get_category(test_db, child.id)
    assert (row.status, row.deprecated_reason) == ("deprecated", "own reason")
    assert await _picker_codes(test_db, "dep-own") == ["parent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("depth", [1, 2])
async def test_restore_is_refused_under_a_deprecated_ancestor(test_db, depth):
    group = await _group(test_db, code=f"dep-refuse-{depth}")
    top = await _item(test_db, group, "top")
    parent = await _item(test_db, group, "mid", parent_id=top.id) if depth == 2 else top
    child = await _item(test_db, group, "child", parent_id=parent.id)
    await service.deprecate_category(test_db, child.id, "own reason")
    await service.deprecate_category(test_db, top.id, "retired")

    with pytest.raises(AppException) as exc:
        await service.restore_category(test_db, child.id)
    assert exc.value.status_code == 409
    row = await service.get_category(test_db, child.id)
    assert row.status == "deprecated"


@pytest.mark.asyncio
async def test_restore_under_an_active_parent_still_works(test_db):
    group = await _group(test_db, code="dep-ok")
    parent = await _item(test_db, group, "parent")
    child = await _item(test_db, group, "child", parent_id=parent.id)
    await service.deprecate_category(test_db, child.id, "own reason")

    row = await service.restore_category(test_db, child.id)
    assert row.status == "active"


@pytest.mark.asyncio
async def test_picker_is_ordered_by_order_index_then_name(test_db):
    """No test pinned this before #106 moved the ordering out of SQL."""
    group = await _group(test_db, code="ordered")
    for code, name, order in [("c", "Charlie", 2), ("b", "Bravo", 1),
                              ("a2", "Alpha", 1), ("z", "Zulu", 0)]:
        row = await _item(test_db, group, code, name=name)
        await service.update_category(test_db, row.id, UpdateCategoryRequest(order_index=order))

    names = [c.name for c in await service.list_by_group_code(test_db, "ordered")]
    assert names == ["Zulu", "Alpha", "Bravo", "Charlie"]


# ---------------------------------------------------------------------------
# audit_after_commit when the database is gone (#107 review). A dropped
# connection fails the audit commit AND the reload after rollback; neither may
# escape, or a change that is already committed comes back as a 500.
# ---------------------------------------------------------------------------


class _DeadSession:
    """Every call fails, the way a session does after the connection drops."""

    def add(self, obj):
        pass

    async def flush(self):
        raise ConnectionError("connection lost")

    async def commit(self):
        raise ConnectionError("connection lost")

    async def rollback(self):
        raise ConnectionError("connection lost")

    async def refresh(self, obj):
        raise ConnectionError("connection lost")


@pytest.mark.asyncio
async def test_audit_helper_never_raises_even_when_recovery_fails(caplog):
    from app.core.audit import audit_after_commit

    caplog.set_level("ERROR")
    await audit_after_commit(
        _DeadSession(), user_id=None, action="create", module="category-groups",
        entity_id="abc", refresh=(object(),),
    )
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "audit entry lost" in messages
    # The failed recovery is reported too, not swallowed in its place.
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) >= 2
