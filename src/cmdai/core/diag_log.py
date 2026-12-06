"""Lightweight rotating diagnostic logger writing to logs/cmdai.log."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from typing import Optional

_LOGGER_NAME = "cmdai.diag"
_LEVEL_MAP = {
    "off": logging.CRITICAL + 10,
    "errors": logging.ERROR,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "debug": logging.DEBUG,
}


def get_diag_logger(log_dir: Optional[str] = None) -> logging.Logger:
    logger = logging.getLogger(_LOGGER_NAME)
    if not logger.handlers:
        target_dir = log_dir or os.path.join(os.getcwd(), "logs")
        try:
            os.makedirs(target_dir, exist_ok=True)
            handler = RotatingFileHandler(
                os.path.join(target_dir, "cmdai.log"),
                maxBytes=1_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
            logger.addHandler(handler)
        except Exception:
            logger.addHandler(logging.NullHandler())
        logger.propagate = False
    _sync_level(logger)
    return logger


def _sync_level(logger: logging.Logger) -> None:
    level_name = "errors"
    try:
        from .settings import get_settings

        sys_cfg = get_settings().config.get("system") or {}
        level_name = str(sys_cfg.get("diag_log_level", "errors") or "errors").lower()
    except Exception:
        pass
    logger.setLevel(_LEVEL_MAP.get(level_name, logging.ERROR))


def log_exception(context: str, exc: BaseException) -> None:
    try:
        logger = get_diag_logger()
        if logger.isEnabledFor(logging.ERROR):
            logger.error("%s: %s", context, exc, exc_info=exc)
    except Exception:
        pass
