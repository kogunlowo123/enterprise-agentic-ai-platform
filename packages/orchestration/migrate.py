"""Apply platform database migrations: ``python -m orchestration.migrate``."""

from __future__ import annotations

import logging

from orchestration.bootstrap import migrate
from persistence import Database
from platform_config import get_settings
from telemetry import configure_logging


def main() -> int:
    configure_logging()
    settings = get_settings()
    db = Database(settings.database_url.get_secret_value(), max_size=2)
    try:
        applied = migrate(db)
    finally:
        db.close()
    logging.getLogger(__name__).info("migrations applied", extra={"applied": applied})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
