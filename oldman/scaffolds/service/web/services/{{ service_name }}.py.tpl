"""Web service entry for {{ service_name }}."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oldman.runtime import WebApplication


class {{ service_class }}(WebApplication):
    """Serve the project's registered Web Apps."""

    def get_ext_config(self) -> Mapping[str, Any]:
        """Sanic-Ext without its API docs; logging stays with oldman."""
        return {
            "oas": False,
            "oas_autodoc": False,
            "logging": False,
        }
