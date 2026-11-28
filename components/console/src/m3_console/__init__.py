"""The console of m3-factory: its web UI, and the service that serves it."""

from m3_console.app import create_app
from m3_console.settings import Settings

__all__ = ["Settings", "create_app"]
