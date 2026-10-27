"""Default Web service for {{ project_name }}."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

{{ admin_import }}from oldman.runtime import WebApplication


class {{ service_class }}(WebApplication):
    """Serve the project's registered Web Apps."""

    def get_ext_config(self) -> Mapping[str, Any]:
        """Sanic-Ext without its API docs; logging stays with oldman."""
        return {
            "oas": False,
            "oas_autodoc": False,
            "logging": False,
        }

    def init(self) -> None:
        """Install what this service adds once the framework's own wiring (templates, sessions, views) is in place."""
        super().init()
        app = self.runtime_app
        if app is None:
            raise RuntimeError("Web runtime was not initialized")
{{ admin_install }}