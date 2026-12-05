"""Where the claim graph keeps its checkpoints: Postgres in production, a SQLite file locally.

A paused claim (waiting for sign-off) lives here, so it can be resumed by another process, after a
restart, days later.

    uv run -m claimhound.agent.checkpoints     # create the Postgres checkpoint tables (a deploy step)
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.base import BaseCheckpointSaver

from claimhound.config import Settings


@contextmanager
def open_checkpointer(settings: Settings) -> Iterator[BaseCheckpointSaver]:
    url = settings.database_url
    if url.startswith("postgresql"):
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        # A pool, because many claim agents checkpoint at once and a long-lived service outlives
        # any single connection. Use a session-mode pooler or a direct connection: the saver
        # prepares statements, which transaction-mode poolers can't keep.
        conninfo = url.replace("postgresql+psycopg://", "postgresql://", 1)
        with ConnectionPool(
            conninfo,
            min_size=1,  # every agent session has its own pool: hold few connections idle
            max_size=10,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        ) as pool:
            saver = PostgresSaver(pool)  # type: ignore[arg-type]
            if settings.checkpoint_setup:
                saver.setup()
            yield saver
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver

        conn = sqlite3.connect(settings.checkpoint_path, check_same_thread=False)
        try:
            yield SqliteSaver(conn)
        finally:
            conn.close()


def migrate(settings: Settings) -> None:
    """Create or update the checkpoint tables, once, before any agent session starts."""
    with open_checkpointer(settings.model_copy(update={"checkpoint_setup": True})):
        pass


if __name__ == "__main__":
    from claimhound.config import settings as current

    migrate(current())
    print("Checkpoint tables are ready.")
