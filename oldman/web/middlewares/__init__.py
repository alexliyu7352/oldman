"""Web middleware entry points."""

from oldman.web.middlewares.timezone import add_timezone_info, install_timezone

__all__ = ["add_timezone_info", "install_timezone"]
