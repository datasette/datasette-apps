"""Internal database schema, applied with sqlite-utils migrations.

Never edit a migration that has shipped in a release - add a new one.
"""

from sqlite_utils import Database
from sqlite_utils.db import DescIndex
from sqlite_utils.migrations import Migrations

from .db import replace_app_links
from .links import parse_app_links

migrations = Migrations("datasette-apps")


async def apply_migrations(datasette):
    def _apply(conn):
        migrations.apply(Database(conn))

    await datasette.get_internal_database().execute_write_fn(_apply)


# The schema as of datasette-apps 0.4a0. Never edit this - add a migration.
SCHEMA_0_4A0 = """
CREATE TABLE IF NOT EXISTS apps (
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
CREATE INDEX IF NOT EXISTS idx_apps_external_updated ON apps(external, updated_at DESC, id);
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


def _backfill_app_links(db: Database):
    """Apps saved before link manifests existed: read them from the
    current HTML. External apps are skipped, m002 deletes them."""
    for (app_id,) in db.execute(
        "SELECT id FROM apps WHERE deleted_at IS NULL AND external = 0"
    ).fetchall():
        row = db.execute(
            """
            SELECT html FROM app_revisions
            WHERE app_id = ? AND html IS NOT NULL
            ORDER BY version DESC LIMIT 1
            """,
            (app_id,),
        ).fetchone()
        links, _ = parse_app_links(row[0] if row else "")
        if links:
            replace_app_links(db.conn, app_id, links)


@migrations()
def m001_initial(db: Database):
    """Bring any database to the schema as of datasette-apps 0.4a0.

    Releases up to 0.4a0 changed the schema without recording migrations,
    by inspecting which tables and columns existed. This is that logic as
    it stood in 0.4a0, so it creates the schema in a new database, upgrades
    one left by any earlier release and does nothing to one from 0.4a0.
    """
    existing_tables = set(db.table_names())
    apps = db["apps"]
    if "apps" in existing_tables:
        app_columns = apps.columns_dict
        if "is_private" not in app_columns:
            apps.add_column("is_private", int, not_null_default=1)
            db.execute("UPDATE apps SET is_private = 0 WHERE external = 1")
            if "app_access" in existing_tables:
                db.execute("""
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
            apps.add_column("stored_queries", str, not_null_default="[]")
        if "deleted_at" not in app_columns:
            apps.add_column("deleted_at", str)
        if "deleted_actor_id" not in app_columns:
            apps.add_column("deleted_actor_id", str)
    if "apps" in existing_tables:
        db.execute("""
            CREATE TABLE IF NOT EXISTS app_sql_databases (
                app_id TEXT NOT NULL REFERENCES apps(id),
                database_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (app_id, database_name)
            )
            """)
        db.execute("""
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
        db.execute("""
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
        if "stored_queries" not in db["app_revisions"].columns_dict:
            db["app_revisions"].add_column("stored_queries", str)
    if "apps" in existing_tables and "app_versions" in existing_tables:
        db.execute("""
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
            WHERE apps.external = 0
              AND NOT EXISTS (
                  SELECT 1
                  FROM app_revisions
                  WHERE app_revisions.app_id = apps.id
              )
            """)
        db.execute("""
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
        db.execute("UPDATE apps SET current_version = 1 WHERE external = 0")
    if "apps" in existing_tables:
        db.execute("""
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
        WHERE apps.external = 0
          AND NOT EXISTS (
              SELECT 1
              FROM app_revisions
              WHERE app_revisions.app_id = apps.id
          )
        """)
        db.execute("""
        UPDATE apps
        SET current_version = 1
        WHERE external = 0
          AND current_version IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM app_revisions
              WHERE app_revisions.app_id = apps.id
                AND app_revisions.version = apps.current_version
          )
        """)
    db["app_versions"].drop(ignore=True)
    # The 0.1a0.dev releases had a table that nothing has used since, and an
    # app_access table with a looser CHECK constraint
    db["app_capability_grants"].drop(ignore=True)
    replace_app_access = (
        "app_access" in existing_tables and "'actor'" in db["app_access"].schema
    )
    if replace_app_access:
        db["app_access"].drop_index("idx_app_access_lookup", ignore=True)
        db.rename_table("app_access", "app_access_old")
    db.executescript(SCHEMA_0_4A0)
    if replace_app_access:
        db.execute("""
            INSERT INTO app_access
            SELECT * FROM app_access_old WHERE subject_type = 'authenticated'
            """)
        db["app_access_old"].drop()
    if "apps" in existing_tables and "app_links" not in existing_tables:
        _backfill_app_links(db)


@migrations()
def m002_remove_external_apps(db: Database):
    """Remove apps registered by other plugins, and the external, path,
    source and metadata columns that only they used.

    table.transform() refuses to drop a column used by a CHECK constraint,
    as external is, so apps is rebuilt with create-copy-drop-rename.
    """
    # Drop search first: the index can be missing rows from databases older
    # than it, and the delete trigger would then fail on those rows
    for trigger in ("apps_ai", "apps_ad", "apps_au"):
        db.execute(f"DROP TRIGGER {trigger}")
    db["apps_fts"].drop()

    external_apps = "(SELECT id FROM apps WHERE external = 1)"
    for table in db.tables:
        for fk in table.foreign_keys:
            if fk.other_table == "apps":
                table.delete_where(f"[{fk.column}] IN {external_apps}")
    db["apps"].delete_where("external = 1")

    db.execute("""
        CREATE TABLE apps_new (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            actor_id TEXT,
            is_private INTEGER NOT NULL DEFAULT 1,
            stored_queries TEXT NOT NULL DEFAULT '[]',
            current_version INTEGER,
            deleted_at TEXT,
            deleted_actor_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (is_private IN (0, 1))
        )
        """)
    columns = ", ".join(db["apps_new"].columns_dict)
    db.execute(f"INSERT INTO apps_new ({columns}) SELECT {columns} FROM apps")
    db["apps"].drop()
    db.rename_table("apps_new", "apps")

    apps = db["apps"]
    apps.create_index([DescIndex("updated_at"), "id"], index_name="idx_apps_updated")
    # Search no longer covers source. This populates the index as well
    apps.enable_fts(["name", "description"], create_triggers=True)
