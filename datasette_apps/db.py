from __future__ import annotations

import json

from .links import parse_app_links


def _create_apps_table_sql(table):
    return f"""
CREATE TABLE IF NOT EXISTS {table} (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{{}}',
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
"""


# Columns that older versions of apps had. Existing tables that still have
# any of them are rebuilt by _rebuild_apps_table().
OBSOLETE_APP_COLUMNS = {"external"}

SCHEMA = _create_apps_table_sql("apps") + """

CREATE TABLE IF NOT EXISTS app_revisions (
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

CREATE INDEX IF NOT EXISTS idx_apps_updated ON apps(updated_at DESC, id);
CREATE INDEX IF NOT EXISTS idx_apps_source ON apps(source);

CREATE VIRTUAL TABLE IF NOT EXISTS apps_fts
USING fts5(name, description, source, content='apps', content_rowid='rowid');

CREATE TRIGGER IF NOT EXISTS apps_ai AFTER INSERT ON apps BEGIN
    INSERT INTO apps_fts(rowid, name, description, source)
    VALUES (new.rowid, new.name, new.description, new.source);
END;

CREATE TRIGGER IF NOT EXISTS apps_ad AFTER DELETE ON apps BEGIN
    INSERT INTO apps_fts(apps_fts, rowid, name, description, source)
    VALUES ('delete', old.rowid, old.name, old.description, old.source);
END;

CREATE TRIGGER IF NOT EXISTS apps_au AFTER UPDATE ON apps BEGIN
    INSERT INTO apps_fts(apps_fts, rowid, name, description, source)
    VALUES ('delete', old.rowid, old.name, old.description, old.source);
    INSERT INTO apps_fts(rowid, name, description, source)
    VALUES (new.rowid, new.name, new.description, new.source);
END;

CREATE TABLE IF NOT EXISTS app_access (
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

CREATE INDEX IF NOT EXISTS idx_app_access_lookup
    ON app_access(action, app_id, subject_type, subject_id);

CREATE TABLE IF NOT EXISTS app_sql_databases (
    app_id TEXT NOT NULL REFERENCES apps(id),
    database_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (app_id, database_name)
);

CREATE INDEX IF NOT EXISTS idx_app_sql_databases_app
    ON app_sql_databases(app_id, database_name);

CREATE TABLE IF NOT EXISTS app_csp_origins (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES apps(id),
    directive TEXT NOT NULL DEFAULT 'connect-src',
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (directive IN ('connect-src')),
    UNIQUE (app_id, directive, origin)
);

CREATE INDEX IF NOT EXISTS idx_app_csp_origins_app
    ON app_csp_origins(app_id, directive);

-- Fragment URLs each app advertises, extracted from the link manifest in
-- its HTML on every save.
CREATE TABLE IF NOT EXISTS app_links (
    app_id TEXT NOT NULL REFERENCES apps(id),
    position INTEGER NOT NULL,
    template TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    params TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (app_id, position)
);

CREATE TABLE IF NOT EXISTS _app_debug_jobs (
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

CREATE INDEX IF NOT EXISTS idx_app_debug_jobs_call
    ON _app_debug_jobs(conversation_id, call_key, created_at DESC);

CREATE TABLE IF NOT EXISTS app_user_state (
    actor_id TEXT NOT NULL,
    app_id TEXT NOT NULL REFERENCES apps(id),
    last_accessed_at TEXT,
    pinned_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor_id, app_id)
);

CREATE INDEX IF NOT EXISTS idx_app_user_state_actor_pinned
    ON app_user_state(actor_id, pinned_at DESC, last_accessed_at DESC, app_id);

CREATE INDEX IF NOT EXISTS idx_app_user_state_actor_recent
    ON app_user_state(actor_id, last_accessed_at DESC, app_id);
"""


def replace_app_links(conn, app_id, links):
    conn.execute("DELETE FROM app_links WHERE app_id = ?", (app_id,))
    conn.executemany(
        """
        INSERT INTO app_links (app_id, position, template, description, params)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (
                app_id,
                position,
                link["template"],
                link["description"],
                json.dumps(link["params"], sort_keys=True),
            )
            for position, link in enumerate(links)
        ],
    )


def _backfill_app_links(conn):
    """Apps saved before link manifests existed: read them from the
    current HTML."""
    for (app_id,) in conn.execute(
        "SELECT id FROM apps WHERE deleted_at IS NULL"
    ).fetchall():
        row = conn.execute(
            """
            SELECT html FROM app_revisions
            WHERE app_id = ? AND html IS NOT NULL
            ORDER BY version DESC LIMIT 1
            """,
            (app_id,),
        ).fetchone()
        links, _ = parse_app_links(row[0] if row else "")
        if links:
            replace_app_links(conn, app_id, links)


def _rebuild_apps_table(conn):
    """Copy apps into a fresh table without the obsolete columns.

    SQLite can't DROP COLUMN a column used by a CHECK constraint or an
    index, so this follows the create-copy-drop-rename recipe. Apps that
    were registered by other plugins (external = 1) are deleted first,
    along with every row in a table that references them.

    The apps_fts index and its triggers are dropped here; the caller must
    recreate them from SCHEMA and then rebuild the index.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(apps)")}
    for trigger in ("apps_ai", "apps_ad", "apps_au"):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    conn.execute("DROP TABLE IF EXISTS apps_fts")
    if "external" in columns:
        child_columns = conn.execute("""
            SELECT m.name, fk."from"
            FROM sqlite_master AS m, pragma_foreign_key_list(m.name) AS fk
            WHERE m.type = 'table' AND fk."table" = 'apps'
            """).fetchall()
        for table, column in child_columns:
            conn.execute(f"""
                DELETE FROM [{table}]
                WHERE [{column}] IN (SELECT id FROM apps WHERE external = 1)
                """)
        conn.execute("DELETE FROM apps WHERE external = 1")
    conn.execute(_create_apps_table_sql("apps_new"))
    kept = ", ".join(
        row[1]
        for row in conn.execute("PRAGMA table_info(apps_new)")
        if row[1] in columns
    )
    conn.execute(f"INSERT INTO apps_new ({kept}) SELECT {kept} FROM apps")
    conn.execute("DROP TABLE apps")
    conn.execute("ALTER TABLE apps_new RENAME TO apps")


async def ensure_tables(datasette):
    internal_db = datasette.get_internal_database()

    def create_schema(conn):
        rebuilt_apps_table = False
        existing_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "apps" in existing_tables:
            app_columns = {row[1] for row in conn.execute("PRAGMA table_info(apps)")}
            if "is_private" not in app_columns:
                conn.execute(
                    "ALTER TABLE apps ADD COLUMN is_private INTEGER NOT NULL DEFAULT 1"
                )
                if "app_access" in existing_tables:
                    conn.execute("""
                        UPDATE apps
                        SET is_private = 0
                        WHERE id IN (
                            SELECT app_id
                            FROM app_access
                            WHERE action = 'view-app'
                              AND subject_type = 'authenticated'
                              AND allow = 1
                        )
                        """)
            if "stored_queries" not in app_columns:
                conn.execute(
                    "ALTER TABLE apps ADD COLUMN stored_queries TEXT NOT NULL DEFAULT '[]'"
                )
            if "deleted_at" not in app_columns:
                conn.execute("ALTER TABLE apps ADD COLUMN deleted_at TEXT")
            if "deleted_actor_id" not in app_columns:
                conn.execute("ALTER TABLE apps ADD COLUMN deleted_actor_id TEXT")
            if app_columns & OBSOLETE_APP_COLUMNS:
                _rebuild_apps_table(conn)
                rebuilt_apps_table = True
        if "apps" in existing_tables:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_sql_databases (
                    app_id TEXT NOT NULL REFERENCES apps(id),
                    database_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (app_id, database_name)
                )
                """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_csp_origins (
                    id INTEGER PRIMARY KEY,
                    app_id TEXT NOT NULL REFERENCES apps(id),
                    directive TEXT NOT NULL DEFAULT 'connect-src',
                    origin TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    CHECK (directive IN ('connect-src')),
                    UNIQUE (app_id, directive, origin)
                )
                """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_revisions (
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
                )
                """)
            revision_columns = {
                row[1] for row in conn.execute("PRAGMA table_info(app_revisions)")
            }
            if "stored_queries" not in revision_columns:
                conn.execute("ALTER TABLE app_revisions ADD COLUMN stored_queries TEXT")
        if "apps" in existing_tables and "app_versions" in existing_tables:
            conn.execute("""
                INSERT INTO app_revisions (
                    app_id, version, actor_id, name, description, html,
                    is_private, sql_databases, stored_queries, csp_origins,
                    changed_fields, created_at
                )
                SELECT
                    apps.id,
                    1,
                    apps.actor_id,
                    apps.name,
                    apps.description,
                    COALESCE(
                        (
                            SELECT app_versions.html
                            FROM app_versions
                            WHERE app_versions.app_id = apps.id
                              AND app_versions.version = apps.current_version
                            LIMIT 1
                        ),
                        (
                            SELECT app_versions.html
                            FROM app_versions
                            WHERE app_versions.app_id = apps.id
                            ORDER BY app_versions.version DESC
                            LIMIT 1
                        ),
                        ''
                    ),
                    apps.is_private,
                    COALESCE(
                        (
                            SELECT json_group_array(database_name)
                            FROM (
                                SELECT database_name
                                FROM app_sql_databases
                                WHERE app_sql_databases.app_id = apps.id
                                ORDER BY database_name
                            )
                        ),
                        '[]'
                    ),
                    apps.stored_queries,
                    COALESCE(
                        (
                            SELECT json_group_array(origin)
                            FROM (
                                SELECT origin
                                FROM app_csp_origins
                                WHERE app_csp_origins.app_id = apps.id
                                  AND directive = 'connect-src'
                                ORDER BY origin
                            )
                        ),
                        '[]'
                    ),
                    '["name", "description", "html", "is_private", "sql_databases", "stored_queries", "csp_origins"]',
                    apps.updated_at
                FROM apps
                WHERE NOT EXISTS (
                      SELECT 1
                      FROM app_revisions
                      WHERE app_revisions.app_id = apps.id
                  )
                """)
            conn.execute("""
                UPDATE app_revisions
                SET html = (
                    SELECT app_versions.html
                    FROM app_versions
                    WHERE app_versions.app_id = app_revisions.app_id
                    ORDER BY app_versions.version DESC
                    LIMIT 1
                )
                WHERE version = 1
                  AND (html IS NULL OR html = '')
                  AND EXISTS (
                      SELECT 1
                      FROM app_versions
                      WHERE app_versions.app_id = app_revisions.app_id
                        AND app_versions.html != ''
                  )
                """)
            conn.execute("UPDATE apps SET current_version = 1")
        if "apps" in existing_tables:
            conn.execute("""
            INSERT INTO app_revisions (
                app_id, version, actor_id, name, description, html,
                is_private, sql_databases, stored_queries, csp_origins,
                changed_fields, created_at
            )
            SELECT
                apps.id,
                1,
                apps.actor_id,
                apps.name,
                apps.description,
                '',
                apps.is_private,
                COALESCE(
                    (
                        SELECT json_group_array(database_name)
                        FROM (
                            SELECT database_name
                            FROM app_sql_databases
                            WHERE app_sql_databases.app_id = apps.id
                            ORDER BY database_name
                        )
                    ),
                    '[]'
                ),
                apps.stored_queries,
                COALESCE(
                    (
                        SELECT json_group_array(origin)
                        FROM (
                            SELECT origin
                            FROM app_csp_origins
                            WHERE app_csp_origins.app_id = apps.id
                              AND directive = 'connect-src'
                            ORDER BY origin
                        )
                    ),
                    '[]'
                ),
                '["name", "description", "html", "is_private", "sql_databases", "stored_queries", "csp_origins"]',
                apps.updated_at
            FROM apps
            WHERE NOT EXISTS (
                  SELECT 1
                  FROM app_revisions
                  WHERE app_revisions.app_id = apps.id
              )
            """)
            conn.execute("""
            UPDATE apps
            SET current_version = 1
            WHERE current_version IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM app_revisions
                  WHERE app_revisions.app_id = apps.id
                    AND app_revisions.version = apps.current_version
              )
            """)
        conn.execute("DROP TABLE IF EXISTS app_versions")
        conn.executescript(SCHEMA)
        if rebuilt_apps_table:
            conn.execute("INSERT INTO apps_fts(apps_fts) VALUES ('rebuild')")
        if "apps" in existing_tables and "app_links" not in existing_tables:
            _backfill_app_links(conn)

    await internal_db.execute_write_fn(create_schema)
