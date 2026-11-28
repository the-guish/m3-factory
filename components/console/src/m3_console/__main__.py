"""``m3-console``: serve the console until interrupted."""

from __future__ import annotations

import logging
import sys

import uvicorn

from m3_console.app import create_app
from m3_console.settings import Settings, SettingsError


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings.from_env()
        app = create_app(settings)
    except (SettingsError, FileNotFoundError) as e:
        print(f"m3-console: {e}", file=sys.stderr)
        sys.exit(2)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        log_level="info",
    )


if __name__ == "__main__":
    main()
