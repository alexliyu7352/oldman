"""App declarations: one `AppConfig` per App package, and the registry that loads the Apps a service lists.

@author:alex
@date:2026/7/14
@time:18:44
"""

__author__ = "alex"

from oldman.apps.config import (
    AppConfig,
    AppNotInstalledError,
    AppSettingsNotDefinedError,
    AppSettingsNotReadyError,
)
from oldman.apps.registry import AppRegistry

__all__ = [
    "AppConfig",
    "AppNotInstalledError",
    "AppRegistry",
    "AppSettingsNotDefinedError",
    "AppSettingsNotReadyError",
]
