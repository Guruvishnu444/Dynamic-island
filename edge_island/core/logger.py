"""Logging setup with rotating file handler and global exception hooks."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import threading
from typing import Optional

_LOGGER_NAME = "edge_island"
_CONFIGURED = False


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """Return a child logger under the edge_island namespace."""
    if name:
        return logging.getLogger(f"{_LOGGER_NAME}.{name}")
    return logging.getLogger(_LOGGER_NAME)


def setup_logging(log_dir: Path, level: int = logging.INFO) -> logging.Logger:
    """Configure rotating file + console logging and global exception hooks."""
    global _CONFIGURED
    logger = logging.getLogger(_LOGGER_NAME)
    if _CONFIGURED:
        return logger

    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "edge_island.log"

    logger.setLevel(level)
    logger.propagate = False

    fmt = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(level)
    logger.addHandler(file_handler)

    # Attach console handler only if stdout/stderr exist (not under pythonw)
    if sys.stderr is not None and hasattr(sys.stderr, "write"):
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(fmt)
        console.setLevel(level)
        logger.addHandler(console)

    _install_exception_hooks(logger)
    _CONFIGURED = True
    logger.info("Logging initialized at %s (pid=%d)", log_file, os.getpid())
    return logger


def _install_exception_hooks(logger: logging.Logger) -> None:
    """Capture uncaught exceptions on main and background threads."""

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "Uncaught exception on main thread",
            exc_info=(exc_type, exc_value, exc_tb),
        )

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        logger.error(
            "Uncaught exception in thread %s",
            args.thread.name if args.thread else "unknown",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
