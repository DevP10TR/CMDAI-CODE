from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .sdk import (
        CMDAIClient,
        Conversation,
        SDKEvent,
        TextDelta,
        ToolEnd,
        ToolStart,
        TurnComplete,
        run_prompt,
        stream_prompt,
    )

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "CMDAIClient",
    "Conversation",
    "SDKEvent",
    "TextDelta",
    "ToolStart",
    "ToolEnd",
    "TurnComplete",
    "run_prompt",
    "stream_prompt",
]


def __getattr__(name: str) -> Any:
    """Import the SDK on first use, so starting the app does not pay for it."""
    if name in __all__:
        from . import sdk

        return getattr(sdk, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
