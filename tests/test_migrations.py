import pytest

from datasette.app import Datasette
from datasette_apps import Registry

MIGRATION_NAMES = ["m001_initial", "m002_remove_external_apps"]


async def _schema(db):
    """This plugin's tables, indexes and triggers, ignoring whitespace"""
    return {
        (row["type"], row["name"]): " ".join((row["sql"] or "").split())
        for row in await db.execute("""
            SELECT type, name, sql FROM sqlite_master
            WHERE name LIKE '%app%' OR tbl_name LIKE '%app%'
            """)
    }


async def _applied_migrations(db):
    return [row["name"] for row in await db.execute("""
            SELECT name FROM _sqlite_migrations
            WHERE migration_set = 'datasette-apps' ORDER BY id
            """)]


async def _table_columns(db, table):
    return [row["name"] for row in await db.execute(f"PRAGMA table_info({table})")]


async def _app_ids_in(db, table):
    return sorted(
        {row["app_id"] for row in await db.execute(f"SELECT app_id FROM {table}")}
    )


async def _assert_healthy(db):
    await db.execute_write("INSERT INTO apps_fts(apps_fts) VALUES ('integrity-check')")
    assert (await db.execute("PRAGMA foreign_key_check")).rows == []
    assert (await db.execute("PRAGMA integrity_check")).rows[0][0] == "ok"


# What each released version of datasette-apps left in the internal database:
# its schema, copied from a database created by that release, plus a few rows.
# None of them recorded migrations.

STORED_HTML = (
    '<h1>Weather</h1><script type="application/json" id="datasette-app-links">'
    '[{"template": "#/city/{id}", "description": "One city"}]</script>'
)

# ----------------------------------------------------------------------
# datasette-apps 0.1a0.dev0 and 0.1a0.dev1
#
# HTML lived in app_versions, sharing in app_access. There was no
# is_private column, and an app_capability_grants table.
# ----------------------------------------------------------------------
DATABASE_0_1A0_DEV = """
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
CREATE TABLE app_versions (
    app_id TEXT NOT NULL REFERENCES apps(id),
    version INTEGER NOT NULL,
    html TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (app_id, version)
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
CREATE TABLE app_access (
    id INTEGER PRIMARY KEY,
    app_id TEXT REFERENCES apps(id),
    action TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT,
    allow INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (subject_type IN ('authenticated', 'actor')),
    CHECK (allow IN (0, 1))
);
CREATE INDEX idx_app_access_lookup
    ON app_access(action, app_id, subject_type, subject_id);
CREATE TABLE app_sql_databases (
    app_id TEXT NOT NULL REFERENCES apps(id),
    database_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (app_id, database_name)
);
CREATE INDEX idx_app_sql_databases_app
    ON app_sql_databases(app_id, database_name);
CREATE TABLE app_csp_origins (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES apps(id),
    directive TEXT NOT NULL DEFAULT 'connect-src',
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (directive IN ('connect-src')),
    UNIQUE (app_id, directive, origin)
);
CREATE INDEX idx_app_csp_origins_app
    ON app_csp_origins(app_id, directive);
CREATE TABLE app_capability_grants (
    app_id TEXT NOT NULL REFERENCES apps(id),
    capability TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (app_id, capability)
);
CREATE INDEX idx_app_capability_grants_capability
    ON app_capability_grants(capability, app_id);
CREATE TABLE app_user_state (
    actor_id TEXT NOT NULL,
    app_id TEXT NOT NULL REFERENCES apps(id),
    last_accessed_at TEXT,
    pinned_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor_id, app_id)
);
CREATE INDEX idx_app_user_state_actor_pinned
    ON app_user_state(actor_id, pinned_at DESC, last_accessed_at DESC, app_id);
CREATE INDEX idx_app_user_state_actor_recent
    ON app_user_state(actor_id, last_accessed_at DESC, app_id);

-- A shared app, a private app with two saved versions and an app
-- registered by another plugin
INSERT INTO apps (
    id, external, name, description, path, source, metadata, actor_id,
    current_version, created_at, updated_at
)
VALUES
    ('stored-app', 0, 'Weather dashboard', 'Forecasts and climate',
     '/-/apps/stored-app', 'datasette-apps', '{}', 'alice', 1,
     '2026-01-01', '2026-01-02'),
    ('private-app', 0, 'Rainfall', 'By month', '/-/apps/private-app',
     'datasette-apps', '{}', 'bob', 2, '2026-01-03', '2026-01-04'),
    ('plugin:weather', 1, 'Weather plugin', 'Plugin forecasts', '/-/weather',
     'plugin', '{}', NULL, NULL, '2026-01-05', '2026-01-05');
INSERT INTO app_versions (app_id, version, html, created_at)
VALUES
    ('stored-app', 1, '<h1>Weather</h1><script type="application/json" id="datasette-app-links">[{"template": "#/city/{id}", "description": "One city"}]</script>', '2026-01-01'),
    ('private-app', 1, '<p>v1</p>', '2026-01-03'),
    ('private-app', 2, '<p>v2</p>', '2026-01-04');
INSERT INTO app_access (
    app_id, action, subject_type, subject_id, allow, created_at, updated_at
)
VALUES
    ('stored-app', 'view-app', 'authenticated', NULL, 1,
     '2026-01-02', '2026-01-02'),
    ('private-app', 'view-app', 'actor', 'carol', 1,
     '2026-01-04', '2026-01-04');
INSERT INTO app_sql_databases (app_id, database_name, created_at, updated_at)
VALUES ('stored-app', 'data', '2026-01-02', '2026-01-02');
INSERT INTO app_capability_grants (app_id, capability, created_at, updated_at)
VALUES ('stored-app', 'sql', '2026-01-02', '2026-01-02');
INSERT INTO app_user_state (
    actor_id, app_id, last_accessed_at, pinned_at, access_count
)
VALUES
    ('alice', 'stored-app', '2026-01-06', '2026-01-06', 3),
    ('alice', 'plugin:weather', '2026-01-06', '2026-01-06', 1);
"""

# ----------------------------------------------------------------------
# datasette-apps 0.1a0, 0.1a1, 0.1a2, 0.1a3 and 0.1a4
#
# These introduced app_revisions, is_private, stored_queries and soft
# deletes.
# ----------------------------------------------------------------------
DATABASE_0_1A0 = """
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
CREATE INDEX idx_app_access_lookup
    ON app_access(action, app_id, subject_type, subject_id);
CREATE TABLE app_sql_databases (
    app_id TEXT NOT NULL REFERENCES apps(id),
    database_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (app_id, database_name)
);
CREATE INDEX idx_app_sql_databases_app
    ON app_sql_databases(app_id, database_name);
CREATE TABLE app_csp_origins (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES apps(id),
    directive TEXT NOT NULL DEFAULT 'connect-src',
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (directive IN ('connect-src')),
    UNIQUE (app_id, directive, origin)
);
CREATE INDEX idx_app_csp_origins_app
    ON app_csp_origins(app_id, directive);
CREATE TABLE app_user_state (
    actor_id TEXT NOT NULL,
    app_id TEXT NOT NULL REFERENCES apps(id),
    last_accessed_at TEXT,
    pinned_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor_id, app_id)
);
CREATE INDEX idx_app_user_state_actor_pinned
    ON app_user_state(actor_id, pinned_at DESC, last_accessed_at DESC, app_id);
CREATE INDEX idx_app_user_state_actor_recent
    ON app_user_state(actor_id, last_accessed_at DESC, app_id);

-- A shared app, a private app with two revisions and an app registered
-- by another plugin
INSERT INTO apps (
    id, external, name, description, path, source, metadata, actor_id,
    is_private, stored_queries, current_version, created_at, updated_at
)
VALUES
    ('stored-app', 0, 'Weather dashboard', 'Forecasts and climate',
     '/-/apps/stored-app', 'datasette-apps', '{}', 'alice', 0, '[]', 1,
     '2026-01-01', '2026-01-02'),
    ('private-app', 0, 'Rainfall', 'By month', '/-/apps/private-app',
     'datasette-apps', '{}', 'bob', 1, '[]', 2, '2026-01-03', '2026-01-04'),
    ('plugin:weather', 1, 'Weather plugin', 'Plugin forecasts', '/-/weather',
     'plugin', '{}', NULL, 0, '[]', NULL, '2026-01-05', '2026-01-05');
INSERT INTO app_revisions (
    app_id, version, actor_id, name, description, html, is_private,
    sql_databases, stored_queries, csp_origins, changed_fields, created_at
)
VALUES
    ('stored-app', 1, 'alice', 'Weather dashboard', 'Forecasts and climate',
     '<h1>Weather</h1><script type="application/json" id="datasette-app-links">[{"template": "#/city/{id}", "description": "One city"}]</script>',
     0, '["data"]', '[]', '[]', '["name", "html"]', '2026-01-01'),
    ('private-app', 1, 'bob', 'Rainfall', 'By month', '<p>v1</p>', 1,
     '[]', '[]', '[]', '["name", "html"]', '2026-01-03'),
    ('private-app', 2, 'bob', NULL, NULL, '<p>v2</p>', NULL,
     NULL, NULL, NULL, '["html"]', '2026-01-04');
INSERT INTO app_sql_databases (app_id, database_name, created_at, updated_at)
VALUES ('stored-app', 'data', '2026-01-02', '2026-01-02');
INSERT INTO app_user_state (
    actor_id, app_id, last_accessed_at, pinned_at, access_count
)
VALUES
    ('alice', 'stored-app', '2026-01-06', '2026-01-06', 3),
    ('alice', 'plugin:weather', '2026-01-06', '2026-01-06', 1);
"""

# ----------------------------------------------------------------------
# datasette-apps 0.2a0 and 0.3a0
#
# These added _app_debug_jobs.
# ----------------------------------------------------------------------
DATABASE_0_2A0 = """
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
CREATE INDEX idx_app_access_lookup
    ON app_access(action, app_id, subject_type, subject_id);
CREATE TABLE app_sql_databases (
    app_id TEXT NOT NULL REFERENCES apps(id),
    database_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (app_id, database_name)
);
CREATE INDEX idx_app_sql_databases_app
    ON app_sql_databases(app_id, database_name);
CREATE TABLE app_csp_origins (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES apps(id),
    directive TEXT NOT NULL DEFAULT 'connect-src',
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (directive IN ('connect-src')),
    UNIQUE (app_id, directive, origin)
);
CREATE INDEX idx_app_csp_origins_app
    ON app_csp_origins(app_id, directive);
CREATE TABLE _app_debug_jobs (
    id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    conversation_id TEXT,
    call_key TEXT,
    app_id TEXT NOT NULL REFERENCES apps(id),
    version INTEGER NOT NULL,
    javascript TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    result TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK (status IN ('pending', 'completed', 'expired'))
);
CREATE INDEX idx_app_debug_jobs_call
    ON _app_debug_jobs(conversation_id, call_key, created_at DESC);
CREATE TABLE app_user_state (
    actor_id TEXT NOT NULL,
    app_id TEXT NOT NULL REFERENCES apps(id),
    last_accessed_at TEXT,
    pinned_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor_id, app_id)
);
CREATE INDEX idx_app_user_state_actor_pinned
    ON app_user_state(actor_id, pinned_at DESC, last_accessed_at DESC, app_id);
CREATE INDEX idx_app_user_state_actor_recent
    ON app_user_state(actor_id, last_accessed_at DESC, app_id);

-- A shared app, a private app with two revisions and an app registered
-- by another plugin
INSERT INTO apps (
    id, external, name, description, path, source, metadata, actor_id,
    is_private, stored_queries, current_version, created_at, updated_at
)
VALUES
    ('stored-app', 0, 'Weather dashboard', 'Forecasts and climate',
     '/-/apps/stored-app', 'datasette-apps', '{}', 'alice', 0, '[]', 1,
     '2026-01-01', '2026-01-02'),
    ('private-app', 0, 'Rainfall', 'By month', '/-/apps/private-app',
     'datasette-apps', '{}', 'bob', 1, '[]', 2, '2026-01-03', '2026-01-04'),
    ('plugin:weather', 1, 'Weather plugin', 'Plugin forecasts', '/-/weather',
     'plugin', '{}', NULL, 0, '[]', NULL, '2026-01-05', '2026-01-05');
INSERT INTO app_revisions (
    app_id, version, actor_id, name, description, html, is_private,
    sql_databases, stored_queries, csp_origins, changed_fields, created_at
)
VALUES
    ('stored-app', 1, 'alice', 'Weather dashboard', 'Forecasts and climate',
     '<h1>Weather</h1><script type="application/json" id="datasette-app-links">[{"template": "#/city/{id}", "description": "One city"}]</script>',
     0, '["data"]', '[]', '[]', '["name", "html"]', '2026-01-01'),
    ('private-app', 1, 'bob', 'Rainfall', 'By month', '<p>v1</p>', 1,
     '[]', '[]', '[]', '["name", "html"]', '2026-01-03'),
    ('private-app', 2, 'bob', NULL, NULL, '<p>v2</p>', NULL,
     NULL, NULL, NULL, '["html"]', '2026-01-04');
INSERT INTO app_sql_databases (app_id, database_name, created_at, updated_at)
VALUES ('stored-app', 'data', '2026-01-02', '2026-01-02');
INSERT INTO app_user_state (
    actor_id, app_id, last_accessed_at, pinned_at, access_count
)
VALUES
    ('alice', 'stored-app', '2026-01-06', '2026-01-06', 3),
    ('alice', 'plugin:weather', '2026-01-06', '2026-01-06', 1);
"""

# ----------------------------------------------------------------------
# datasette-apps 0.4a0
#
# This added app_links. It is the last release before migrations.
# ----------------------------------------------------------------------
DATABASE_0_4A0 = """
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
CREATE INDEX idx_app_access_lookup
    ON app_access(action, app_id, subject_type, subject_id);
CREATE TABLE app_sql_databases (
    app_id TEXT NOT NULL REFERENCES apps(id),
    database_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (app_id, database_name)
);
CREATE INDEX idx_app_sql_databases_app
    ON app_sql_databases(app_id, database_name);
CREATE TABLE app_csp_origins (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES apps(id),
    directive TEXT NOT NULL DEFAULT 'connect-src',
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (directive IN ('connect-src')),
    UNIQUE (app_id, directive, origin)
);
CREATE INDEX idx_app_csp_origins_app
    ON app_csp_origins(app_id, directive);
CREATE TABLE app_links (
    app_id TEXT NOT NULL REFERENCES apps(id),
    position INTEGER NOT NULL,
    template TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    params TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (app_id, position)
);
CREATE TABLE _app_debug_jobs (
    id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    conversation_id TEXT,
    call_key TEXT,
    app_id TEXT NOT NULL REFERENCES apps(id),
    version INTEGER NOT NULL,
    javascript TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    result TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK (status IN ('pending', 'completed', 'expired'))
);
CREATE INDEX idx_app_debug_jobs_call
    ON _app_debug_jobs(conversation_id, call_key, created_at DESC);
CREATE TABLE app_user_state (
    actor_id TEXT NOT NULL,
    app_id TEXT NOT NULL REFERENCES apps(id),
    last_accessed_at TEXT,
    pinned_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor_id, app_id)
);
CREATE INDEX idx_app_user_state_actor_pinned
    ON app_user_state(actor_id, pinned_at DESC, last_accessed_at DESC, app_id);
CREATE INDEX idx_app_user_state_actor_recent
    ON app_user_state(actor_id, last_accessed_at DESC, app_id);

-- A shared app, a private app with two revisions and an app registered
-- by another plugin
INSERT INTO apps (
    id, external, name, description, path, source, metadata, actor_id,
    is_private, stored_queries, current_version, created_at, updated_at
)
VALUES
    ('stored-app', 0, 'Weather dashboard', 'Forecasts and climate',
     '/-/apps/stored-app', 'datasette-apps', '{}', 'alice', 0, '[]', 1,
     '2026-01-01', '2026-01-02'),
    ('private-app', 0, 'Rainfall', 'By month', '/-/apps/private-app',
     'datasette-apps', '{}', 'bob', 1, '[]', 2, '2026-01-03', '2026-01-04'),
    ('plugin:weather', 1, 'Weather plugin', 'Plugin forecasts', '/-/weather',
     'plugin', '{}', NULL, 0, '[]', NULL, '2026-01-05', '2026-01-05');
INSERT INTO app_revisions (
    app_id, version, actor_id, name, description, html, is_private,
    sql_databases, stored_queries, csp_origins, changed_fields, created_at
)
VALUES
    ('stored-app', 1, 'alice', 'Weather dashboard', 'Forecasts and climate',
     '<h1>Weather</h1><script type="application/json" id="datasette-app-links">[{"template": "#/city/{id}", "description": "One city"}]</script>',
     0, '["data"]', '[]', '[]', '["name", "html"]', '2026-01-01'),
    ('private-app', 1, 'bob', 'Rainfall', 'By month', '<p>v1</p>', 1,
     '[]', '[]', '[]', '["name", "html"]', '2026-01-03'),
    ('private-app', 2, 'bob', NULL, NULL, '<p>v2</p>', NULL,
     NULL, NULL, NULL, '["html"]', '2026-01-04');
INSERT INTO app_sql_databases (app_id, database_name, created_at, updated_at)
VALUES ('stored-app', 'data', '2026-01-02', '2026-01-02');
INSERT INTO app_user_state (
    actor_id, app_id, last_accessed_at, pinned_at, access_count
)
VALUES
    ('alice', 'stored-app', '2026-01-06', '2026-01-06', 3),
    ('alice', 'plugin:weather', '2026-01-06', '2026-01-06', 1);
INSERT INTO app_links (app_id, position, template, description, params)
VALUES
    ('stored-app', 0, '#/city/{id}', 'One city', '{"id": {}}'),
    ('plugin:weather', 0, '#/place/{id}', '', '{}');
"""


@pytest.mark.asyncio
async def test_migrations_create_schema_in_new_database():
    datasette = Datasette(memory=True)
    db = datasette.get_internal_database()
    registry = Registry(datasette)
    await registry.ensure_tables()

    assert await _applied_migrations(db) == MIGRATION_NAMES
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
    index_names = {
        row["name"]
        for row in await db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'apps'"
        )
    }
    assert "idx_apps_updated" in index_names
    assert not {"idx_apps_external_updated", "idx_apps_source"} & index_names

    # Applying again does nothing
    schema = await _schema(db)
    await registry.ensure_tables()
    assert await _schema(db) == schema
    assert await _applied_migrations(db) == MIGRATION_NAMES


RELEASED_DATABASES = {
    "0.1a0.dev0": DATABASE_0_1A0_DEV,
    "0.1a0.dev1": DATABASE_0_1A0_DEV,
    "0.1a0": DATABASE_0_1A0,
    "0.1a1": DATABASE_0_1A0,
    "0.1a2": DATABASE_0_1A0,
    "0.1a3": DATABASE_0_1A0,
    "0.1a4": DATABASE_0_1A0,
    "0.2a0": DATABASE_0_2A0,
    "0.3a0": DATABASE_0_2A0,
    "0.4a0": DATABASE_0_4A0,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("version", RELEASED_DATABASES)
async def test_migrations_upgrade_database_from_released_version(version):
    datasette = Datasette(memory=True)
    db = datasette.get_internal_database()
    await db.execute_write_script(RELEASED_DATABASES[version])
    assert "_sqlite_migrations" not in await db.table_names()

    # The plugin's startup hook applies the migrations
    await datasette.invoke_startup()
    assert await _applied_migrations(db) == MIGRATION_NAMES

    # Ends up with exactly the schema a new database gets
    new_datasette = Datasette(memory=True)
    await new_datasette.invoke_startup()
    assert await _schema(db) == await _schema(new_datasette.get_internal_database())

    # The other plugin's app is gone, along with everything that referenced it
    registry = Registry(datasette)
    assert sorted(row["id"] for row in await db.execute("SELECT id FROM apps")) == [
        "private-app",
        "stored-app",
    ]
    assert await _app_ids_in(db, "app_revisions") == ["private-app", "stored-app"]
    for table in ("app_links", "app_user_state", "app_sql_databases"):
        assert await _app_ids_in(db, table) == ["stored-app"]

    # Stored apps keep their data
    stored = await registry.get_app("stored-app")
    assert {
        key: stored[key]
        for key in ("name", "description", "actor_id", "is_private", "updated_at")
    } == {
        "name": "Weather dashboard",
        "description": "Forecasts and climate",
        "actor_id": "alice",
        "is_private": 0,
        "updated_at": "2026-01-02",
    }
    assert (await registry.get_current_version("stored-app"))["html"] == STORED_HTML
    assert await registry.get_sql_databases("stored-app") == ["data"]
    assert await registry.get_links("stored-app") == [
        {"template": "#/city/{id}", "description": "One city", "params": {"id": {}}}
    ]
    private = await registry.get_app("private-app")
    assert private["actor_id"] == "bob"
    assert private["is_private"] == 1
    assert (await registry.get_current_version("private-app"))["html"] == "<p>v2</p>"
    # The 0.1a0.dev versions are collapsed into a single revision
    assert private["current_version"] == (1 if "dev" in version else 2)

    # Search works, and no longer matches on the old source column
    assert [app["id"] for app in await registry.list_apps(q="weather")] == [
        "stored-app"
    ]
    assert await registry.list_apps(q="datasette") == []

    # Triggers keep the search index in step with the rebuilt table
    await registry.update_stored_app("stored-app", "Climate tracker", "", STORED_HTML)
    assert await registry.list_apps(q="weather") == []
    assert [app["id"] for app in await registry.list_apps(q="climate")] == [
        "stored-app"
    ]
    new_app = await registry.create_stored_app(
        actor_id="bob", name="Snowfall", description="", html=""
    )
    assert [app["id"] for app in await registry.list_apps(q="snowfall")] == [
        new_app["id"]
    ]
    await _assert_healthy(db)


@pytest.mark.asyncio
async def test_failed_migration_is_rolled_back_and_retried(monkeypatch):
    from datasette_apps.migrations import migrations

    datasette = Datasette(memory=True)
    db = datasette.get_internal_database()
    await db.execute_write_script(DATABASE_0_4A0)
    before = await _schema(db)

    m002 = migrations._migrations[1]
    original = m002.fn

    def fails_part_way(sqlite_utils_db):
        original(sqlite_utils_db)
        raise RuntimeError("migration failed")

    monkeypatch.setattr(m002, "fn", fails_part_way)
    registry = Registry(datasette)
    with pytest.raises(RuntimeError, match="migration failed"):
        # The plugin's startup hook applies migrations
        await datasette.invoke_startup()
    assert await _schema(db) == before
    assert (await db.execute("SELECT count(*) FROM apps")).single_value() == 3

    monkeypatch.setattr(m002, "fn", original)
    await registry.ensure_tables()
    assert await _applied_migrations(db) == MIGRATION_NAMES
    assert (await db.execute("SELECT count(*) FROM apps")).single_value() == 2
    await _assert_healthy(db)


# Unusual states that databases from the earliest releases could be in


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
    await datasette.invoke_startup()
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
    await datasette.invoke_startup()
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
    await datasette.invoke_startup()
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
    await datasette.invoke_startup()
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
    await datasette.invoke_startup()
    await registry.ensure_tables()

    assert await registry.get_access_mode("private-app") == "private"
    assert await registry.get_access_mode("shared-app") == "not-private"
    assert await registry.get_app("external-app") is None
