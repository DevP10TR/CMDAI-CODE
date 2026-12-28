"""How full the model's context is, from the server's own numbers.

The size of the last request and answer comes from the server. What was added
since then, and what is streaming in right now, is estimated on top of it.
"""

from __future__ import annotations

from typing import Any, Dict, List

from .resource_limits import estimate_token_count


class ContextMeter:
    def __init__(self) -> None:
        self.overhead: int = 0  # instructions and tool descriptions
        self.measured: int = 0  # last request plus its answer, as the server counted them
        self.count: int = 0  # how many messages `measured` covers
        self._live: Dict[Any, int] = {}
        self._cache: tuple = ()

    def start_step(self, overhead: int) -> None:
        self.overhead = max(0, int(overhead))
        self._live = {}

    def set_live(self, key: Any, chars: int) -> None:
        """Characters received so far for one part of the answer."""
        self._live[key] = max(self._live.get(key, 0), int(chars))

    def finish_step(self, prompt_tokens: int = 0, completion_tokens: int = 0, count: int = 0) -> None:
        if prompt_tokens > 0:
            self.measured = int(prompt_tokens) + max(0, int(completion_tokens))
            self.count = max(0, int(count))
        self._live = {}

    def forget(self) -> None:
        """The history was rewritten, so the measured size no longer fits it."""
        self.measured = self.count = 0
        self._live = {}

    def shrink(self, before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> None:
        """Old results were left out of the request: take away their share of the measured size."""
        if not self.measured:
            return
        old, new = estimate_token_count(before), estimate_token_count(after)
        conversation = max(0, self.measured - self.overhead)
        self.measured -= max(0, conversation - round(conversation * new / old))

    def total(self, messages: List[Dict[str, Any]]) -> int:
        # The answer itself may not be in the list yet, hence the one missing message.
        fits = self.measured > 0 and len(messages) >= self.count - 1
        base, tail = (self.measured, messages[self.count:]) if fits else (self.overhead, messages)
        last = tail[-1] if tail else {}
        key = (fits, len(messages), len(tail), len(str(last.get("content") or "")) if isinstance(last, dict) else 0)
        if not self._cache or self._cache[0] != key:
            self._cache = (key, estimate_token_count(tail) if tail else 0)
        return base + self._cache[1] + sum(list(self._live.values())) // 4
