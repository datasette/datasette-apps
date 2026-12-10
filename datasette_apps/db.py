from __future__ import annotations

import json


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
