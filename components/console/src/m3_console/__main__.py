"""``m3-console``: serve the console until interrupted."""

from __future__ import annotations

import logging
import os
import sys

import uvicorn

from m3_console.app import create_app
from m3_console.settings import Settings, SettingsError

HOST_ENV = "M3_FACTORY_CONSOLE_HOST"
PORT_ENV = "M3_FACTORY_CONSOLE_PORT"


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        app = create_app(Settings.from_env())
    except (SettingsError, FileNotFoundError) as e:
        print(f"m3-console: {e}", file=sys.stderr)
        sys.exit(2)
    uvicorn.run(
        app,
        host=os.environ.get(HOST_ENV, "0.0.0.0"),  # a container serves every interface
        port=int(os.environ.get(PORT_ENV, "8080")),
        proxy_headers=True,
        log_level="info",
    )


if __name__ == "__main__":
    main()
