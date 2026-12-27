"""TUI widget components (re-exported for backwards compatibility)."""

from .helpers import (
    build_diff_text_from_details,
    copy_text_to_clipboard,
    get_lexer_for_path,
    is_api_error_message,
    subprocess_run_copy,
)
from .step_group import StepGroup
from .cards import AssistantTurnCard, ToolBlock
from .live_tool import LiveToolIndicator
from .thinking_block import LoadingBlock, ThinkingBlock
from .todo_bar import TodoPreviewBar
from .user_card import ClickableMessage, UserMessageCard
from .input_box import (
    ApprovalBar,
    ApprovalDiffPreview,
    AutoExpandingInput,
    HintRow,
    QueueBar,
)
from .side_chat import SideChatPane
from .status_bars import (
    BottomStatusBar,
    SessionNewTabBtn,
    SessionTabCloseBtn,
    SessionTabItem,
    SessionTabsBar,
    TimelineArrow,
    TimelineDot,
    TimelineRail,
)

__all__ = [
    "ApprovalBar",
    "ApprovalDiffPreview",
    "AssistantTurnCard",
    "AutoExpandingInput",
    "BottomStatusBar",
    "ClickableMessage",
    "HintRow",
    "LiveToolIndicator",
    "LoadingBlock",
    "QueueBar",
    "SessionNewTabBtn",
    "SessionTabCloseBtn",
    "SessionTabItem",
    "SessionTabsBar",
    "SideChatPane",
    "ThinkingBlock",
    "TimelineArrow",
    "TimelineDot",
    "TimelineRail",
    "TodoPreviewBar",
    "StepGroup",
    "ToolBlock",
    "UserMessageCard",
    "build_diff_text_from_details",
    "copy_text_to_clipboard",
    "get_lexer_for_path",
    "is_api_error_message",
    "subprocess_run_copy",
]
