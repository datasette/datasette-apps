import pytest
from datasette.app import Datasette

from datasette_apps import Registry


@pytest.mark.asyncio
async def test_pin_routes_and_catalog_order():
    datasette = Datasette(
        memory=True,
        config={"permissions": {"view-app": {"id": "*"}}},
    )
    registry = Registry(datasette)
    await registry.create_stored_app(
        actor_id="bob",
        name="First app",
        description="",
        html="",
        is_private=False,
    )
    second = await registry.create_stored_app(
        actor_id="bob",
        name="Second app",
        description="",
        html="",
        is_private=False,
    )
    second_id = second["id"]

    index = await datasette.client.get("/-/apps", actor={"id": "alice"})
    assert index.status_code == 200
    assert f'action="/-/apps/{second_id}/pin"' in index.text
    assert 'class="datasette-app-button datasette-app-pin-button"' in index.text
    assert 'aria-label="Pin Second app"' in index.text

    response = await datasette.client.post(
        f"/-/apps/{second_id}/pin",
        actor={"id": "alice"},
        data={"next": "/-/apps?q=app"},
    )
    assert response.status_code == 302
    assert response.headers["location"] == "/-/apps?q=app"

    index = await datasette.client.get("/-/apps", actor={"id": "alice"})
    assert index.status_code == 200
    assert index.text.index("Second app") < index.text.index("First app")
    assert f'action="/-/apps/{second_id}/unpin"' in index.text
    assert 'class="datasette-app-button datasette-app-pin-button"' in index.text
    assert 'aria-label="Unpin Second app"' in index.text

    await datasette.client.post(f"/-/apps/{second_id}/unpin", actor={"id": "alice"})
    state = await registry.get_user_state("alice", second_id)
    assert state["pinned_at"] is None


@pytest.mark.asyncio
async def test_homepage_shows_three_recent_pinned_apps():
    datasette = Datasette(
        memory=True,
        config={"permissions": {"view-app": {"id": "*"}}},
    )
    registry = Registry(datasette)
    for i in range(4):
        app = await registry.create_stored_app(
            actor_id="bob",
            name=f"App {i}",
            description=f"Description {i}",
            html="",
            is_private=False,
        )
        app_id = app["id"]
        await registry.set_pinned("alice", app_id, True)
        await registry.record_access("alice", app_id)

    response = await datasette.client.get("/", actor={"id": "alice"})
    assert response.status_code == 200
    assert "Pinned apps" in response.text
    assert "App 3" in response.text
    assert "App 2" in response.text
    assert "App 1" in response.text
    assert "App 0" not in response.text


@pytest.mark.asyncio
async def test_stored_app_view_includes_pin_controls():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice",
        name="Pinned tool",
        description="Can be pinned from its app page",
        html="<!DOCTYPE html><title>Pinned tool</title>",
    )

    view = await datasette.client.get(f"/-/apps/{app['id']}", actor={"id": "alice"})
    assert view.status_code == 200
    assert 'href="/-/apps"' in view.text
    assert ">All apps</a>" in view.text
    assert f'href="/-/apps/{app["id"]}/edit"' in view.text
    assert "datasette-app-button" in view.text
    assert f'action="/-/apps/{app["id"]}/pin"' in view.text
    assert 'aria-label="Pin Pinned tool"' in view.text

    response = await datasette.client.post(
        f'/-/apps/{app["id"]}/pin',
        actor={"id": "alice"},
        data={"next": f"/-/apps/{app['id']}"},
    )
    assert response.status_code == 302
    assert response.headers["location"] == f"/-/apps/{app['id']}"

    view = await datasette.client.get(f"/-/apps/{app['id']}", actor={"id": "alice"})
    assert view.status_code == 200
    assert f'action="/-/apps/{app["id"]}/unpin"' in view.text
    assert 'aria-label="Unpin Pinned tool"' in view.text
