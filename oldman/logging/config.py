"""Pure logging configuration generation for Oldman runtimes."""

from __future__ import annotations

import copy
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

ColorPolicy = Literal["auto", "always", "never"]

_MAIN_HANDLERS = ["console", "file"]


LOGGING_CONFIG_DEFAULTS: dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "generic": {
            "()": "oldman.logging.formatters.ConsoleFormatter",
            "format": "%(asctime)s [%(process)s] [%(levelname)s] %(message)s",
            "datefmt": "[%Y-%m-%d %H:%M:%S %z]",
            "color": "auto",
            "stream": "ext://sys.stdout",
        },
        "error": {
            "()": "oldman.logging.formatters.ConsoleFormatter",
            "format": "%(asctime)s [%(process)s] [%(levelname)s] %(message)s",
            "datefmt": "[%Y-%m-%d %H:%M:%S %z]",
            "color": "auto",
            "stream": "ext://sys.stderr",
        },
        "access": {
            "()": "oldman.logging.formatters.AccessConsoleFormatter",
            "datefmt": "[%Y-%m-%d %H:%M:%S %z]",
            "color": "auto",
            "stream": "ext://sys.stdout",
        },
        "no_color": {
            "class": "oldman.logging.formatters.PlainTextFormatter",
            "format": ("%(asctime)s [%(process)s] [%(levelname)s] [%(filename)s:%(lineno)s]  %(message)s"),
            "datefmt": "[%Y-%m-%d %H:%M:%S %z]",
        },
        "no_color_access": {
            "class": "oldman.logging.formatters.PlainTextAccessFormatter",
            "datefmt": "[%Y-%m-%d %H:%M:%S %z]",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "generic",
            "stream": "ext://sys.stdout",
        },
        "error_console": {
            "class": "logging.StreamHandler",
            "formatter": "error",
            "stream": "ext://sys.stderr",
        },
        "access_console": {
            "class": "logging.StreamHandler",
            "formatter": "access",
            "stream": "ext://sys.stdout",
        },
        "file": {
            "class": "oldman.logging.handlers.AtomicAppendFileHandler",
            "formatter": "no_color",
            "filename": "logs/oldman.log",
            "when": "D",
            "interval": 1,
            "backupCount": 3,
            "encoding": "utf-8",
        },
        "access_file": {
            "class": "oldman.logging.handlers.AtomicAppendFileHandler",
            "formatter": "no_color_access",
            "filename": "logs/oldman_access.log",
            "when": "D",
            "interval": 1,
            "backupCount": 3,
            "encoding": "utf-8",
        },
        "database_file": {
            "class": "oldman.logging.handlers.AtomicAppendFileHandler",
            "formatter": "no_color",
            "filename": "logs/oldman_database.log",
            "when": "D",
            "interval": 1,
            "backupCount": 3,
            "encoding": "utf-8",
        },
    },
    "root": {"level": logging.INFO, "handlers": _MAIN_HANDLERS.copy()},
    "loggers": {
        "default": {
            "level": logging.INFO,
            "handlers": _MAIN_HANDLERS.copy(),
            "propagate": False,
        },
        "oldman": {"level": logging.INFO, "handlers": [], "propagate": True},
        "sqlalchemy": {
            "level": logging.INFO,
            "handlers": ["console", "database_file"],
            "propagate": False,
        },
        "sqlalchemy.engine": {"level": logging.INFO, "handlers": [], "propagate": True},
        "sqlalchemy.pool": {"level": logging.INFO, "handlers": [], "propagate": True},
        "sqlalchemy.orm": {"level": logging.INFO, "handlers": [], "propagate": True},
        "oldman_server.root": {
            "level": logging.INFO,
            "handlers": _MAIN_HANDLERS.copy(),
            "propagate": False,
        },
        "oldman_server.error": {
            "level": logging.INFO,
            "handlers": ["error_console", "file"],
            "propagate": False,
        },
        "oldman_server.access": {
            "level": logging.INFO,
            "handlers": ["access_console", "access_file"],
            "propagate": False,
        },
        "oldman_server.server": {
            "level": logging.INFO,
            "handlers": _MAIN_HANDLERS.copy(),
            "propagate": False,
        },
        "oldman_server.websockets": {
            "level": logging.INFO,
            "handlers": _MAIN_HANDLERS.copy(),
            "propagate": False,
        },
    },
}


@dataclass(frozen=True, slots=True)
class RotationSettings:
    """How the file sinks roll over, mirroring the fields on LoggingConfig."""

    when: str | None = "D"
    interval: int = 1
    max_bytes: int = 0
    backup_count: int = 3


def _deep_merge(target: dict[str, Any], override: Mapping[str, Any]) -> None:
    """Merge nested mappings without sharing mutable values with the caller."""
    for key, value in override.items():
        current = target.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            _deep_merge(current, value)
        else:
            target[key] = copy.deepcopy(value)


def _normalize_app_name(app_name: str) -> str:
    """Retain the historical lowercase and space-to-underscore file prefix."""
    return app_name.lower().strip().replace(" ", "_")


def build_sink_config(
    app_name: str,
    logger_path: str | os.PathLike[str],
    logger_level: int,
    color: ColorPolicy,
    overrides: Mapping[str, Any] | None = None,
    *,
    rotation: RotationSettings | None = None,
) -> dict[str, Any]:
    """Build one independent sink configuration without opening any handlers.

    `rotation` comes from settings. It used to be hardcoded here as daily with three
    backups, which meant a deployment could not change how much log history it keeps or
    switch to size-based rollover without replacing the whole config dict.
    """
    config = copy.deepcopy(LOGGING_CONFIG_DEFAULTS)
    config["root"]["level"] = logger_level
    for logger_config in config["loggers"].values():
        logger_config["level"] = logger_level

    # Preserve the existing suppression of noisy SQLAlchemy internals outside DEBUG.
    if logger_level > logging.DEBUG:
        for logger_name in ("sqlalchemy.engine", "sqlalchemy.pool", "sqlalchemy.orm"):
            config["loggers"][logger_name]["level"] = logging.WARNING

    config["formatters"]["generic"]["color"] = color
    config["formatters"]["error"]["color"] = color
    config["formatters"]["access"]["color"] = color

    prefix = _normalize_app_name(app_name)
    directory = Path(logger_path)
    config["handlers"]["file"]["filename"] = str(directory / f"{prefix}.log")
    config["handlers"]["access_file"]["filename"] = str(directory / f"{prefix}_access.log")
    config["handlers"]["database_file"]["filename"] = str(directory / f"{prefix}_database.log")

    resolved_rotation = RotationSettings() if rotation is None else rotation
    for handler_name in ("file", "access_file", "database_file"):
        handler = config["handlers"][handler_name]
        handler["backupCount"] = resolved_rotation.backup_count
        if resolved_rotation.when is None:
            # Size rollover: the handler rejects both being set, so the time keys go away.
            handler.pop("when", None)
            handler.pop("interval", None)
            handler["maxBytes"] = resolved_rotation.max_bytes
        else:
            handler.pop("maxBytes", None)
            handler["when"] = resolved_rotation.when
            handler["interval"] = resolved_rotation.interval

    if overrides:
        _deep_merge(config, overrides)

    return config


__all__ = [
    "ColorPolicy",
    "LOGGING_CONFIG_DEFAULTS",
    "RotationSettings",
    "build_sink_config",
]
