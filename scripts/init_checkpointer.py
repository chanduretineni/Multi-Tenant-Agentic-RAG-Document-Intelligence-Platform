"""Create the LangGraph checkpoint tables (idempotent): ``python scripts/init_checkpointer.py``."""

from __future__ import annotations

import asyncio
import sys

from app.agent.checkpointer import open_checkpointer
from app.config import get_settings


async def main() -> None:
    async with open_checkpointer(get_settings()) as saver:
        await saver.setup()
    print("LangGraph checkpoint tables are ready")


if __name__ == "__main__":
    if sys.platform == "win32":  # psycopg async cannot run on the default ProactorEventLoop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
