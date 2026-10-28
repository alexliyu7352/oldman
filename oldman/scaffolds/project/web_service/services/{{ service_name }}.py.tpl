"""Default Web service for {{ project_name }}."""

from __future__ import annotations

{{ admin_import }}from oldman.runtime import WebApplication


class {{ service_class }}(WebApplication):
    """Serve the project's registered Web Apps."""

    def init(self) -> None:
        """Install what this service adds once the framework's own wiring (templates, sessions, views) is in place."""
        super().init()
        app = self.runtime_app
        if app is None:
            raise RuntimeError("Web runtime was not initialized")
{{ admin_install }}