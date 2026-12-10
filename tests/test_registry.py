import pytest

from datasette.app import Datasette
from datasette_apps import Registry


@pytest.mark.asyncio
async def test_registry_search_uses_fts5():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)

    weather = await registry.create_stored_app(
        actor_id="alice",
        name="Weather dashboard",
        description="Forecasts and climate",
        html="",
    )
    await registry.create_stored_app(
        actor_id="alice",
        name="News reader",
        description="Headlines and authors",
        html="",
    )

    apps = await registry.list_apps(q="forecast")
    assert [app["id"] for app in apps] == [weather["id"]]


@pytest.mark.asyncio
async def test_registry_records_access_and_pins_apps():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice", name="One", description="", html=""
    )

    await registry.record_access("alice", app["id"])
    await registry.record_access("alice", app["id"])
    await registry.set_pinned("alice", app["id"], True)

    state = await registry.get_user_state("alice", app["id"])
    assert state["access_count"] == 2
    assert state["last_accessed_at"] is not None
    assert state["pinned_at"] is not None

    await registry.set_pinned("alice", app["id"], False)
    state = await registry.get_user_state("alice", app["id"])
    assert state["pinned_at"] is None


@pytest.mark.asyncio
async def test_registry_stores_sql_database_allow_list():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice",
        name="SQL app",
        description="",
        html="",
    )

    await registry.set_sql_databases(app["id"], ["_memory", "_memory", "content"])

    assert await registry.get_sql_databases(app["id"]) == ["_memory", "content"]

    await registry.set_sql_databases(app["id"], [])

    assert await registry.get_sql_databases(app["id"]) == []


@pytest.mark.asyncio
async def test_registry_stores_stored_query_allow_list():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice",
        name="Query app",
        description="",
        html="",
    )

    await registry.set_stored_queries(
        app["id"], ["content/report", "content/report", "_memory/one"]
    )

    assert await registry.get_stored_queries(app["id"]) == [
        "_memory/one",
        "content/report",
    ]

    await registry.set_stored_queries(app["id"], [])

    assert await registry.get_stored_queries(app["id"]) == []


@pytest.mark.asyncio
async def test_registry_create_stored_app_and_save_versions():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)

    app = await registry.create_stored_app(
        actor_id="alice",
        name="My app",
        description="An HTML app",
        html="<h1>Hello</h1>",
    )

    assert len(app["id"]) == 26
    assert app["id"] == app["id"].lower()
    assert app["current_version"] == 1
    assert app["actor_id"] == "alice"
    assert app["is_private"] == 1

    version = await registry.get_current_version(app["id"])
    assert version["version"] == 1
    assert version["html"] == "<h1>Hello</h1>"

    await registry.update_stored_app(
        app["id"], "My app", "An HTML app", "<h1>Updated</h1>"
    )
    app = await registry.get_app(app["id"])
    version = await registry.get_current_version(app["id"])
    assert app["current_version"] == 2
    assert version["version"] == 2
    assert version["html"] == "<h1>Updated</h1>"


@pytest.mark.asyncio
async def test_registry_soft_deletes_stored_app_but_keeps_recoverable_rows():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice",
        name="Soft deleted app",
        description="Kept for recovery",
        html="<h1>Hello</h1>",
        sql_databases=["_memory"],
        stored_queries=["_memory/report"],
        csp_origins=["https://api.github.com"],
    )
    await registry.update_stored_app(
        app["id"],
        "Soft deleted app",
        "Updated before delete",
        "<h1>Updated</h1>",
        actor_id="alice",
    )
    await registry.record_access("alice", app["id"])
    await registry.set_pinned("alice", app["id"], True)

    await registry.delete_stored_app(app["id"], actor_id="alice")

    assert await registry.get_app(app["id"]) is None
    assert [listed["id"] for listed in await registry.list_apps(q="Soft")] == []
    assert [listed["id"] for listed in await registry.list_pinned_apps("alice")] == []

    deleted_app = await registry.get_app(app["id"], include_deleted=True)
    assert deleted_app["deleted_at"] is not None
    assert deleted_app["deleted_actor_id"] == "alice"
    assert deleted_app["name"] == "Soft deleted app"

    assert await registry.get_current_version(app["id"]) is None
    assert await registry.get_version(app["id"], 1) is None
    assert await registry.list_versions(app["id"]) == []
    assert (await registry.get_current_version(app["id"], include_deleted=True))[
        "version"
    ] == 2
    deleted_versions = await registry.list_versions(app["id"], include_deleted=True)
    assert [revision["version"] for revision in deleted_versions] == [2, 1]

    db = datasette.get_internal_database()
    revision_count = (
        await db.execute(
            "SELECT count(*) AS count FROM app_revisions WHERE app_id = ?",
            [app["id"]],
        )
    ).first()["count"]
    sql_database_count = (
        await db.execute(
            "SELECT count(*) AS count FROM app_sql_databases WHERE app_id = ?",
            [app["id"]],
        )
    ).first()["count"]
    csp_origin_count = (
        await db.execute(
            "SELECT count(*) AS count FROM app_csp_origins WHERE app_id = ?",
            [app["id"]],
        )
    ).first()["count"]
    user_state_count = (
        await db.execute(
            "SELECT count(*) AS count FROM app_user_state WHERE app_id = ?",
            [app["id"]],
        )
    ).first()["count"]
    assert revision_count == 2
    assert sql_database_count == 1
    assert csp_origin_count == 1
    assert user_state_count == 1

    await db.execute_write(
        """
        UPDATE apps
        SET deleted_at = NULL,
            deleted_actor_id = NULL
        WHERE id = ?
        """,
        [app["id"]],
    )

    recovered = await registry.get_app(app["id"])
    assert recovered["id"] == app["id"]
    assert (await registry.get_current_version(app["id"]))["version"] == 2


@pytest.mark.asyncio
async def test_registry_uses_app_revisions_delta_log_for_settings_changes():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice",
        name="My app",
        description="Initial",
        html="<h1>Hello</h1>",
    )

    await registry.set_access_mode(app["id"], "not-private")

    app = await registry.get_app(app["id"])
    current = await registry.get_current_version(app["id"])
    second = await registry.get_version(app["id"], 2)
    revisions = await registry.list_versions(app["id"])

    assert app["current_version"] == 2
    assert current["version"] == 2
    assert current["html"] == "<h1>Hello</h1>"
    assert current["is_private"] == 0
    assert second["html"] == "<h1>Hello</h1>"
    assert second["revision_html"] is None
    assert second["changed_fields"] == ["is_private"]
    assert [revision["version"] for revision in revisions] == [2, 1]

    rows = await datasette.get_internal_database().execute(
        """
        SELECT version, html, is_private, changed_fields
        FROM app_revisions
        WHERE app_id = ?
        ORDER BY version
        """,
        [app["id"]],
    )
    assert [dict(row) for row in rows.rows] == [
        {
            "version": 1,
            "html": "<h1>Hello</h1>",
            "is_private": 1,
            "changed_fields": '["name", "description", "html", "is_private", "sql_databases", "stored_queries", "csp_origins"]',
        },
        {
            "version": 2,
            "html": None,
            "is_private": 0,
            "changed_fields": '["is_private"]',
        },
    ]


@pytest.mark.asyncio
async def test_revision_forward_fill_resolves_each_version_as_of_that_version():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice", name="N1", description="D1", html="H1"
    )
    app_id = app["id"]
    # v2 changes only html, v3 only name, v4 only description.
    await registry.update_stored_app(app_id, "N1", "D1", "H2")
    await registry.update_stored_app(app_id, "N2", "D1", "H2")
    await registry.update_stored_app(app_id, "N2", "D2", "H2")

    v1 = await registry.get_version(app_id, 1)
    v2 = await registry.get_version(app_id, 2)
    v3 = await registry.get_version(app_id, 3)
    current = await registry.get_current_version(app_id)

    # Each version resolves to the most recent non-null value at or before it.
    assert (v1["name"], v1["description"], v1["html"]) == ("N1", "D1", "H1")
    assert (v2["name"], v2["description"], v2["html"]) == ("N1", "D1", "H2")
    assert (v3["name"], v3["description"], v3["html"]) == ("N2", "D1", "H2")
    assert current["version"] == 4
    assert (current["name"], current["description"], current["html"]) == (
        "N2",
        "D2",
        "H2",
    )
    # The raw (per-revision) columns only carry the field that actually changed.
    assert v3["revision_name"] == "N2"
    assert v3["revision_html"] is None
    assert v3["changed_fields"] == ["name"]


@pytest.mark.asyncio
async def test_revision_forward_fill_survives_many_single_field_edits():
    # The pathological shape for the old correlated-subquery approach: one field
    # (html) edited many times while the others were set once at creation.
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice", name="Stable", description="Stable desc", html="start"
    )
    app_id = app["id"]
    for i in range(1, 61):
        await registry.update_stored_app(app_id, "Stable", "Stable desc", f"v{i}")

    revisions = await registry.list_versions(app_id)
    assert len(revisions) == 61
    # Every revision still resolves the name/description set only at v1.
    assert all(r["name"] == "Stable" for r in revisions)
    assert all(r["description"] == "Stable desc" for r in revisions)

    assert (await registry.get_version(app_id, 1))["html"] == "start"
    assert (await registry.get_version(app_id, 2))["html"] == "v1"
    assert (await registry.get_version(app_id, 31))["html"] == "v30"
    assert (await registry.get_current_version(app_id))["html"] == "v60"


@pytest.mark.asyncio
async def test_revision_forward_fill_does_not_bleed_between_apps():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app_a = await registry.create_stored_app(
        actor_id="alice", name="A1", description="DA", html="HA"
    )
    app_b = await registry.create_stored_app(
        actor_id="bob", name="B1", description="DB", html="HB"
    )
    # Interleave edits; each app changes a different field.
    await registry.update_stored_app(app_a["id"], "A2", "DA", "HA")  # a: name
    await registry.update_stored_app(app_b["id"], "B1", "DB", "HB2")  # b: html
    await registry.set_csp_origins(app_a["id"], ["https://a.example.com"])
    await registry.set_sql_databases(app_b["id"], ["_memory"])

    current_a = await registry.get_current_version(app_a["id"])
    current_b = await registry.get_current_version(app_b["id"])

    assert (current_a["name"], current_a["description"], current_a["html"]) == (
        "A2",
        "DA",
        "HA",
    )
    assert current_a["csp_origins"] == ["https://a.example.com"]
    assert current_a["sql_databases"] == []
    assert (current_b["name"], current_b["description"], current_b["html"]) == (
        "B1",
        "DB",
        "HB2",
    )
    assert current_b["sql_databases"] == ["_memory"]
    assert current_b["csp_origins"] == []

    # No value from app B ever leaks into app A's resolved history (and vice versa).
    for revision in await registry.list_versions(app_a["id"]):
        assert revision["name"] in {"A1", "A2"}
        assert revision["html"] == "HA"
        assert revision["sql_databases"] == []
    for revision in await registry.list_versions(app_b["id"]):
        assert revision["name"] == "B1"
        assert revision["html"] in {"HB", "HB2"}
        assert revision["csp_origins"] == []


@pytest.mark.asyncio
async def test_registry_records_data_and_network_access_revision_deltas():
    datasette = Datasette(memory=True)
    registry = Registry(datasette)
    app = await registry.create_stored_app(
        actor_id="alice",
        name="My app",
        description="Initial",
        html="<h1>Hello</h1>",
    )

    await registry.set_sql_databases(app["id"], ["_memory"])
    await registry.set_stored_queries(app["id"], ["_memory/report"])
    await registry.set_csp_origins(app["id"], ["https://api.github.com"])

    current = await registry.get_current_version(app["id"])
    sql_revision = await registry.get_version(app["id"], 2)
    stored_query_revision = await registry.get_version(app["id"], 3)
    csp_revision = await registry.get_version(app["id"], 4)

    assert current["version"] == 4
    assert current["html"] == "<h1>Hello</h1>"
    assert current["sql_databases"] == ["_memory"]
    assert current["stored_queries"] == ["_memory/report"]
    assert current["csp_origins"] == ["https://api.github.com"]
    assert sql_revision["revision_html"] is None
    assert sql_revision["changed_fields"] == ["sql_databases"]
    assert sql_revision["sql_databases"] == ["_memory"]
    assert stored_query_revision["revision_html"] is None
    assert stored_query_revision["changed_fields"] == ["stored_queries"]
    assert stored_query_revision["stored_queries"] == ["_memory/report"]
    assert csp_revision["revision_html"] is None
    assert csp_revision["changed_fields"] == ["csp_origins"]
    assert csp_revision["csp_origins"] == ["https://api.github.com"]


@pytest.mark.asyncio
async def test_ensure_tables_drops_old_app_versions_table():
    datasette = Datasette(memory=True)

    def create_old_table(conn):
        conn.executescript("""
            CREATE TABLE apps (
                id TEXT PRIMARY KEY,
                external INTEGER NOT NULL DEFAULT 0,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                actor_id TEXT,
                is_private INTEGER NOT NULL DEFAULT 1,
                current_version INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (external IN (0, 1)),
                CHECK (is_private IN (0, 1))
            );
            CREATE TABLE app_versions (
                app_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                html TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (app_id, version)
            );
            INSERT INTO apps (
                id, external, name, description, path, source, metadata,
                actor_id, is_private, current_version, created_at, updated_at
            )
            VALUES (
                'old', 0, 'Old', '', '/-/apps/old', 'datasette-apps', '{}',
                'alice', 1, 1, '2026-01-01', '2026-01-01'
            );
            INSERT INTO app_versions (app_id, version, html, created_at)
            VALUES ('old', 1, '<h1>Old</h1>', '2026-01-01');
            """)

    await datasette.get_internal_database().execute_write_fn(create_old_table)
    await Registry(datasette).ensure_tables()

    table_rows = await datasette.get_internal_database().execute("""
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name IN ('app_versions', 'app_revisions')
        ORDER BY name
        """)
    assert [row["name"] for row in table_rows.rows] == ["app_revisions"]


@pytest.mark.asyncio
async def test_ensure_tables_collapses_old_app_versions_to_one_revision():
    datasette = Datasette(memory=True)

    def create_old_app(conn):
        conn.executescript("""
            CREATE TABLE apps (
                id TEXT PRIMARY KEY,
                external INTEGER NOT NULL DEFAULT 0,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                actor_id TEXT,
                is_private INTEGER NOT NULL DEFAULT 1,
                current_version INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (external IN (0, 1)),
                CHECK (is_private IN (0, 1))
            );
            CREATE TABLE app_versions (
                app_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                html TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (app_id, version)
            );
            CREATE TABLE app_sql_databases (
                app_id TEXT NOT NULL,
                database_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (app_id, database_name)
            );
            CREATE TABLE app_csp_origins (
                id INTEGER PRIMARY KEY,
                app_id TEXT NOT NULL,
                directive TEXT NOT NULL DEFAULT 'connect-src',
                origin TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (directive IN ('connect-src')),
                UNIQUE (app_id, directive, origin)
            );
            INSERT INTO apps (
                id, external, name, description, path, source, metadata,
                actor_id, is_private, current_version, created_at, updated_at
            )
            VALUES (
                'old-app', 0, 'Old name', 'Old description',
                '/-/apps/old-app', 'datasette-apps', '{}',
                'alice', 0, 2, '2026-01-01', '2026-01-03'
            );
            INSERT INTO app_versions (app_id, version, html, created_at)
            VALUES
                ('old-app', 1, '<h1>First</h1>', '2026-01-01'),
                ('old-app', 2, '<h1>Second</h1>', '2026-01-02');
            INSERT INTO app_sql_databases (
                app_id, database_name, created_at, updated_at
            )
            VALUES ('old-app', 'data', '2026-01-01', '2026-01-01');
            INSERT INTO app_csp_origins (
                app_id, directive, origin, created_at, updated_at
            )
            VALUES (
                'old-app', 'connect-src', 'https://api.example.com',
                '2026-01-01', '2026-01-01'
            );
            """)

    await datasette.get_internal_database().execute_write_fn(create_old_app)
    registry = Registry(datasette)
    await registry.ensure_tables()

    app = await registry.get_app("old-app")
    current = await registry.get_current_version("old-app")
    revisions = await registry.list_versions("old-app")

    assert app["current_version"] == 1
    assert current["version"] == 1
    assert current["name"] == "Old name"
    assert current["description"] == "Old description"
    assert current["html"] == "<h1>Second</h1>"
    assert current["is_private"] == 0
    assert current["sql_databases"] == ["data"]
    assert current["csp_origins"] == ["https://api.example.com"]
    assert [revision["version"] for revision in revisions] == [1]


@pytest.mark.asyncio
async def test_ensure_tables_recovers_html_if_partial_revision_migration_exists():
    datasette = Datasette(memory=True)

    def create_partial_migration(conn):
        conn.executescript("""
            CREATE TABLE apps (
                id TEXT PRIMARY KEY,
                external INTEGER NOT NULL DEFAULT 0,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                actor_id TEXT,
                is_private INTEGER NOT NULL DEFAULT 1,
                current_version INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (external IN (0, 1)),
                CHECK (is_private IN (0, 1))
            );
            CREATE TABLE app_versions (
                app_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                html TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (app_id, version)
            );
            CREATE TABLE app_revisions (
                app_id TEXT NOT NULL REFERENCES apps(id),
                version INTEGER NOT NULL,
                actor_id TEXT,
                name TEXT,
                description TEXT,
                html TEXT,
                is_private INTEGER,
                sql_databases TEXT,
                stored_queries TEXT,
                csp_origins TEXT,
                changed_fields TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                PRIMARY KEY (app_id, version),
                CHECK (is_private IN (0, 1) OR is_private IS NULL)
            );
            INSERT INTO apps (
                id, external, name, description, path, source, metadata,
                actor_id, is_private, current_version, created_at, updated_at
            )
            VALUES (
                'partial-app', 0, 'Partial', '', '/-/apps/partial-app',
                'datasette-apps', '{}', 'alice', 0, 1,
                '2026-01-01', '2026-01-03'
            );
            INSERT INTO app_versions (app_id, version, html, created_at)
            VALUES
                ('partial-app', 1, '<h1>Old HTML</h1>', '2026-01-01'),
                ('partial-app', 2, '<h1>Latest HTML</h1>', '2026-01-02');
            INSERT INTO app_revisions (
                app_id, version, actor_id, name, description, html,
                is_private, sql_databases, stored_queries, csp_origins,
                changed_fields, created_at
            )
            VALUES (
                'partial-app', 1, 'alice', 'Partial', '', '',
                0, '[]', '[]', '[]',
                '["name", "description", "html", "is_private", "sql_databases", "stored_queries", "csp_origins"]',
                '2026-01-03'
            );
            """)

    await datasette.get_internal_database().execute_write_fn(create_partial_migration)
    registry = Registry(datasette)
    await registry.ensure_tables()

    current = await registry.get_current_version("partial-app")
    table_rows = await datasette.get_internal_database().execute("""
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name = 'app_versions'
        """)

    assert current["html"] == "<h1>Latest HTML</h1>"
    assert [row["name"] for row in table_rows.rows] == []


@pytest.mark.asyncio
async def test_ensure_tables_creates_placeholder_revision_for_apps_without_history():
    datasette = Datasette(memory=True)

    def create_app_without_history(conn):
        conn.executescript("""
            CREATE TABLE apps (
                id TEXT PRIMARY KEY,
                external INTEGER NOT NULL DEFAULT 0,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                actor_id TEXT,
                is_private INTEGER NOT NULL DEFAULT 1,
                current_version INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (external IN (0, 1)),
                CHECK (is_private IN (0, 1))
            );
            INSERT INTO apps (
                id, external, name, description, path, source, metadata,
                actor_id, is_private, current_version, created_at, updated_at
            )
            VALUES (
                'historyless', 0, 'Historyless', '',
                '/-/apps/historyless', 'datasette-apps', '{}',
                'alice', 0, 3, '2026-01-01', '2026-01-03'
            );
            """)

    await datasette.get_internal_database().execute_write_fn(create_app_without_history)
    registry = Registry(datasette)
    await registry.ensure_tables()

    app = await registry.get_app("historyless")
    current = await registry.get_current_version("historyless")

    assert app["current_version"] == 1
    assert current["version"] == 1
    assert current["name"] == "Historyless"
    assert current["html"] == ""
    assert current["is_private"] == 0
    assert current["changed_fields"] == [
        "name",
        "description",
        "html",
        "is_private",
        "sql_databases",
        "stored_queries",
        "csp_origins",
    ]


@pytest.mark.asyncio
async def test_ensure_tables_migrates_old_access_rows_to_is_private():
    datasette = Datasette(memory=True)

    def setup_old_schema(conn):
        conn.executescript("""
            CREATE TABLE apps (
                id TEXT PRIMARY KEY,
                external INTEGER NOT NULL DEFAULT 0,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                actor_id TEXT,
                current_version INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (external IN (0, 1))
            );
            CREATE TABLE app_access (
                id INTEGER PRIMARY KEY,
                app_id TEXT REFERENCES apps(id),
                action TEXT NOT NULL,
                subject_type TEXT NOT NULL,
                subject_id TEXT,
                allow INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (subject_type IN ('authenticated')),
                CHECK (allow IN (0, 1))
            );
            INSERT INTO apps (
                id, external, name, description, path, source, metadata,
                actor_id, current_version, created_at, updated_at
            )
            VALUES
                ('private-app', 0, 'Private', '', '/-/apps/private-app', 'datasette-apps', '{}', 'alice', 1, '2026-01-01', '2026-01-01'),
                ('shared-app', 0, 'Shared', '', '/-/apps/shared-app', 'datasette-apps', '{}', 'alice', 1, '2026-01-01', '2026-01-01'),
                ('external-app', 1, 'External', '', '/-/external', 'plugin', '{}', NULL, NULL, '2026-01-01', '2026-01-01');
            INSERT INTO app_access (
                app_id, action, subject_type, subject_id, allow, created_at, updated_at
            )
            VALUES (
                'shared-app', 'view-app', 'authenticated', NULL, 1, '2026-01-01', '2026-01-01'
            );
            """)

    await datasette.get_internal_database().execute_write_fn(setup_old_schema)
    registry = Registry(datasette)
    await registry.ensure_tables()

    assert await registry.get_access_mode("private-app") == "private"
    assert await registry.get_access_mode("shared-app") == "not-private"
    assert await registry.get_app("external-app") is None


OLD_APPS_SCHEMA_WITH_EXTERNAL = """
CREATE TABLE apps (
    id TEXT PRIMARY KEY,
    external INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}',
    actor_id TEXT,
    is_private INTEGER NOT NULL DEFAULT 1,
    stored_queries TEXT NOT NULL DEFAULT '[]',
    current_version INTEGER,
    deleted_at TEXT,
    deleted_actor_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (external IN (0, 1)),
    CHECK (is_private IN (0, 1))
);
CREATE INDEX idx_apps_updated ON apps(updated_at DESC, id);
CREATE INDEX idx_apps_external_updated ON apps(external, updated_at DESC, id);
CREATE INDEX idx_apps_source ON apps(source);
CREATE VIRTUAL TABLE apps_fts
USING fts5(name, description, source, content='apps', content_rowid='rowid');
CREATE TRIGGER apps_ai AFTER INSERT ON apps BEGIN
    INSERT INTO apps_fts(rowid, name, description, source)
    VALUES (new.rowid, new.name, new.description, new.source);
END;
CREATE TRIGGER apps_ad AFTER DELETE ON apps BEGIN
    INSERT INTO apps_fts(apps_fts, rowid, name, description, source)
    VALUES ('delete', old.rowid, old.name, old.description, old.source);
END;
CREATE TRIGGER apps_au AFTER UPDATE ON apps BEGIN
    INSERT INTO apps_fts(apps_fts, rowid, name, description, source)
    VALUES ('delete', old.rowid, old.name, old.description, old.source);
    INSERT INTO apps_fts(rowid, name, description, source)
    VALUES (new.rowid, new.name, new.description, new.source);
END;
CREATE TABLE app_revisions (
    app_id TEXT NOT NULL REFERENCES apps(id),
    version INTEGER NOT NULL,
    actor_id TEXT,
    name TEXT,
    description TEXT,
    html TEXT,
    is_private INTEGER,
    sql_databases TEXT,
    stored_queries TEXT,
    csp_origins TEXT,
    changed_fields TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (app_id, version),
    CHECK (is_private IN (0, 1) OR is_private IS NULL)
);
CREATE TABLE app_links (
    app_id TEXT NOT NULL REFERENCES apps(id),
    position INTEGER NOT NULL,
    template TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    params TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (app_id, position)
);
CREATE TABLE app_user_state (
    actor_id TEXT NOT NULL,
    app_id TEXT NOT NULL REFERENCES apps(id),
    last_accessed_at TEXT,
    pinned_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor_id, app_id)
);
"""


async def _table_columns(db, table):
    return [row["name"] for row in (await db.execute(f"PRAGMA table_info({table})"))]


async def _assert_current_apps_schema(db):
    assert await _table_columns(db, "apps") == [
        "id",
        "name",
        "description",
        "actor_id",
        "is_private",
        "stored_queries",
        "current_version",
        "deleted_at",
        "deleted_actor_id",
        "created_at",
        "updated_at",
    ]
    assert await _table_columns(db, "apps_fts") == ["name", "description"]
    index_names = [
        row["name"]
        for row in await db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'apps'"
        )
    ]
    assert "idx_apps_external_updated" not in index_names
    assert "idx_apps_source" not in index_names
    assert "idx_apps_updated" in index_names


async def _app_ids_in(db, table):
    return sorted(
        {row["app_id"] for row in await db.execute(f"SELECT app_id FROM {table}")}
    )


@pytest.mark.asyncio
async def test_ensure_tables_removes_external_apps_and_obsolete_columns():
    datasette = Datasette(memory=True)
    db = datasette.get_internal_database()

    def setup_old_schema(conn):
        conn.executescript(OLD_APPS_SCHEMA_WITH_EXTERNAL + """
            INSERT INTO apps (
                id, external, name, description, path, source, metadata,
                actor_id, is_private, current_version, created_at, updated_at
            )
            VALUES
                ('external-app', 1, 'Weather plugin', 'Plugin forecasts',
                 '/-/weather', 'plugin', '{}', NULL, 0, NULL,
                 '2026-01-01', '2026-01-01'),
                ('stored-app', 0, 'Weather dashboard', 'Forecasts and climate',
                 '/-/apps/stored-app', 'datasette-apps', '{}', 'alice', 0, 1,
                 '2026-01-02', '2026-01-02');
            INSERT INTO app_revisions (
                app_id, version, actor_id, name, description, html, is_private,
                sql_databases, stored_queries, csp_origins, changed_fields,
                created_at
            )
            VALUES (
                'stored-app', 1, 'alice', 'Weather dashboard',
                'Forecasts and climate', '<h1>Weather</h1>', 0, '[]', '[]',
                '[]', '["name"]', '2026-01-02'
            );
            INSERT INTO app_links (app_id, position, template)
            VALUES ('external-app', 0, '#/place/{id}'),
                   ('stored-app', 0, '#/city/{id}');
            INSERT INTO app_user_state (
                actor_id, app_id, last_accessed_at, pinned_at, access_count
            )
            VALUES ('alice', 'external-app', '2026-01-03', '2026-01-03', 2),
                   ('alice', 'stored-app', '2026-01-03', NULL, 1);
            """)

    await db.execute_write_fn(setup_old_schema)
    registry = Registry(datasette)
    await registry.ensure_tables()

    await _assert_current_apps_schema(db)
    assert [row["id"] for row in await db.execute("SELECT id FROM apps")] == [
        "stored-app"
    ]
    for table in ("app_revisions", "app_links", "app_user_state"):
        assert await _app_ids_in(db, table) == ["stored-app"]

    app = await registry.get_app("stored-app")
    assert app["name"] == "Weather dashboard"
    assert app["actor_id"] == "alice"
    assert app["current_version"] == 1
    assert (await registry.get_current_version("stored-app"))["html"] == (
        "<h1>Weather</h1>"
    )
    assert await registry.get_links("stored-app") == [
        {"template": "#/city/{id}", "description": "", "params": {}}
    ]
    assert [app["id"] for app in await registry.list_apps(q="weather")] == [
        "stored-app"
    ]

    # Triggers keep the rebuilt search index in step with the new table
    await registry.update_stored_app(
        "stored-app", "Climate tracker", "", "<h1>Weather</h1>"
    )
    assert await registry.list_apps(q="weather") == []
    assert [app["id"] for app in await registry.list_apps(q="climate")] == [
        "stored-app"
    ]
    new_app = await registry.create_stored_app(
        actor_id="bob", name="Rainfall", description="", html=""
    )
    assert [app["id"] for app in await registry.list_apps(q="rainfall")] == [
        new_app["id"]
    ]

    # Running the migration again is harmless
    await registry.ensure_tables()
    assert sorted(row["id"] for row in await db.execute("SELECT id FROM apps")) == (
        sorted(["stored-app", new_app["id"]])
    )
    assert [app["id"] for app in await registry.list_apps(q="climate")] == [
        "stored-app"
    ]
    await db.execute_write("INSERT INTO apps_fts(apps_fts) VALUES ('integrity-check')")
    assert (await db.execute("PRAGMA foreign_key_check")).rows == []
    assert (await db.execute("PRAGMA integrity_check")).rows[0][0] == "ok"


@pytest.mark.asyncio
async def test_ensure_tables_removes_path_source_and_metadata_columns():
    # A database already migrated by a version that dropped external but
    # still had the path, source and metadata columns
    datasette = Datasette(memory=True)
    db = datasette.get_internal_database()

    def setup_old_schema(conn):
        conn.executescript("""
            CREATE TABLE apps (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                actor_id TEXT,
                is_private INTEGER NOT NULL DEFAULT 1,
                stored_queries TEXT NOT NULL DEFAULT '[]',
                current_version INTEGER,
                deleted_at TEXT,
                deleted_actor_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (is_private IN (0, 1))
            );
            CREATE INDEX idx_apps_updated ON apps(updated_at DESC, id);
            CREATE INDEX idx_apps_source ON apps(source);
            CREATE VIRTUAL TABLE apps_fts
            USING fts5(name, description, source, content='apps', content_rowid='rowid');
            CREATE TRIGGER apps_ai AFTER INSERT ON apps BEGIN
                INSERT INTO apps_fts(rowid, name, description, source)
                VALUES (new.rowid, new.name, new.description, new.source);
            END;
            CREATE TRIGGER apps_ad AFTER DELETE ON apps BEGIN
                INSERT INTO apps_fts(apps_fts, rowid, name, description, source)
                VALUES ('delete', old.rowid, old.name, old.description, old.source);
            END;
            CREATE TRIGGER apps_au AFTER UPDATE ON apps BEGIN
                INSERT INTO apps_fts(apps_fts, rowid, name, description, source)
                VALUES ('delete', old.rowid, old.name, old.description, old.source);
                INSERT INTO apps_fts(rowid, name, description, source)
                VALUES (new.rowid, new.name, new.description, new.source);
            END;
            INSERT INTO apps (
                id, name, description, path, source, metadata, actor_id,
                is_private, current_version, deleted_at, deleted_actor_id,
                created_at, updated_at
            )
            VALUES
                ('stored-app', 'Weather dashboard', 'Forecasts', '/-/apps/stored-app',
                 'datasette-apps', '{}', 'alice', 0, 1, NULL, NULL,
                 '2026-01-02', '2026-01-03'),
                ('deleted-app', 'Old weather', '', '/-/apps/deleted-app',
                 'datasette-apps', '{}', 'bob', 1, 1, '2026-01-04', 'bob',
                 '2026-01-01', '2026-01-04');
            """)

    await db.execute_write_fn(setup_old_schema)
    registry = Registry(datasette)
    await registry.ensure_tables()

    await _assert_current_apps_schema(db)
    app = await registry.get_app("stored-app")
    assert {key: app[key] for key in ("name", "actor_id", "is_private")} == {
        "name": "Weather dashboard",
        "actor_id": "alice",
        "is_private": 0,
    }
    assert app["updated_at"] == "2026-01-03"
    deleted = await registry.get_app("deleted-app", include_deleted=True)
    assert deleted["deleted_at"] == "2026-01-04"
    assert deleted["deleted_actor_id"] == "bob"
    assert [app["id"] for app in await registry.list_apps(q="weather")] == [
        "stored-app"
    ]
    # Rows that matched only on the old source column no longer match
    assert await registry.list_apps(q="datasette") == []

    await registry.ensure_tables()
    await _assert_current_apps_schema(db)
    await db.execute_write("INSERT INTO apps_fts(apps_fts) VALUES ('integrity-check')")
    assert [app["id"] for app in await registry.list_apps(q="forecasts")] == [
        "stored-app"
    ]
