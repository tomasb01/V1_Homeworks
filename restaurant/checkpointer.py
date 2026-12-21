"""Where the graph keeps each week's run, including the run that waits for the chef.

One week = one thread. The store lives OUTSIDE every process, so a run that stopped on
the chef survives a restart (and later: a new pod). CHECKPOINT_URL picks it:

    sqlite:///data/checkpoints.sqlite     the default: a file next to the project
    postgresql://user@host:5432/db        in the cluster (password from PGPASSWORD, never in the URL)
"""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = f"sqlite:///{ROOT / 'data' / 'checkpoints.sqlite'}"


@asynccontextmanager
async def open_checkpointer(url: str | None = None):
    url = url or os.environ.get("CHECKPOINT_URL", DEFAULT_URL)
    if url.startswith(("postgresql://", "postgres://")):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(url) as saver:
            await _setup_postgres(saver)
            yield saver
        return
    if not url.startswith("sqlite:///"):
        raise ValueError(f"Unsupported CHECKPOINT_URL {url!r}: use sqlite:///path or postgresql://...")
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    path = Path(url.removeprefix("sqlite:///"))
    path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        yield saver


async def _setup_postgres(saver) -> None:
    """Create the checkpoint tables. Two pods starting together may race on it: retry once."""
    try:
        await saver.setup()
    except Exception:  # noqa: BLE001 - the other pod created the tables first
        await asyncio.sleep(1)
        await saver.setup()
