"""Orchestrator handoff limits.

``max_handoffs`` controls how many times the Coder phase may hand control back
to the Planner within one orchestrator turn.  ``0`` (or a missing/invalid
value) means **no limit**: the Coder may keep returning to the Planner until it
finishes or the user aborts.

The value comes from the active Orchestrator preset when that preset explicitly
sets one, otherwise from the global ``orchestrator.max_handoffs`` config.
"""

from typing import Any, Dict, Optional

__all__ = [
    "DEFAULT_MAX_HANDOFFS",
    "handoff_allowed",
    "normalize_handoff_limit",
    "resolve_handoff_limit",
]

# 0 = unlimited.
DEFAULT_MAX_HANDOFFS = 0


def normalize_handoff_limit(value: Any) -> int:
    """Return a non-negative limit; invalid/negative values mean unlimited."""
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return 0
    return limit if limit > 0 else 0


def resolve_handoff_limit(
    preset: Optional[Dict[str, Any]],
    config: Optional[Dict[str, Any]] = None,
) -> int:
    """Resolve the effective limit from the global config.

    The Settings screen edits ``orchestrator.max_handoffs``, so the global
    config is authoritative.  A preset value is only used as a fallback when the
    global key is absent (e.g. an old config).
    """
    preset = preset or {}
    config = config or {}
    raw: Any = config.get("max_handoffs")
    if raw is None:
        raw = preset.get("max_handoffs")
    return normalize_handoff_limit(raw)


def handoff_allowed(count: int, limit: int) -> bool:
    """Return True when another Coder → Planner handoff is allowed."""
    limit = normalize_handoff_limit(limit)
    if limit == 0:
        return True
    return int(count) < limit
