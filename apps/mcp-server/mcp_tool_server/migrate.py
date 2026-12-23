"""Apply tool server migrations: ``python -m mcp_tool_server.migrate``."""

from __future__ import annotations

import logging

from mcp_tool_server.config import get_settings
from mcp_tool_server.server import migrate
from persistence import Database
from telemetry import configure_logging


def main() -> int:
    configure_logging()
    db = Database(get_settings().tool_database_url.get_secret_value(), max_size=2)
    try:
        applied = migrate(db)
    finally:
        db.close()
    logging.getLogger(__name__).info("tool server migrations applied", extra={"applied": applied})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
