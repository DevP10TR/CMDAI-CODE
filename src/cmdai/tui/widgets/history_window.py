"""Keeps a long chat fast by laying out only the turns near the viewport.

Textual measures every widget of the chat on each frame, so a long session made
streaming slower with every turn. A finished turn far from the viewport is
"frozen": it keeps its exact height but skips its contents during layout. No
widget is removed, and the turn is laid out again before it scrolls into view.
"""

from __future__ import annotations

from typing import Any, List, Tuple

from textual._arrange import DockArrangeResult
from textual.geometry import Size, Spacing


class FreezableTurn:
    """Mixin for a turn card whose contents can be left out of the layout."""

    _frozen: bool = False

    @property
    def is_frozen(self) -> bool:
        return self._frozen

    def can_freeze(self) -> bool:
        return True

    def freeze(self, height: int) -> None:
        if self._frozen or height <= 0:
            return
        self._frozen = True
        self._clear_arrangement_cache()
        self.styles.height = height

    def thaw(self) -> None:
        if not self._frozen:
            return
        self._frozen = False
        self._clear_arrangement_cache()
        self.styles.height = "auto"

    def arrange(self, size: Size, optimal: bool = False) -> DockArrangeResult:
        if self._frozen:
            return DockArrangeResult([], set(), Spacing())
        return super().arrange(size, optimal)


class HistoryWindow:
    """Freezes and thaws the turns of one scroll container."""

    # Distances from the viewport, in viewport heights. The gap between them
    # stops a turn on the edge from switching back and forth.
    THAW_WITHIN = 1.5
    FREEZE_BEYOND = 2.0
    PASS_INTERVAL = 1.0

    def __init__(self, scroll: Any) -> None:
        self._scroll = scroll

    def _turns(self) -> List[Tuple[Any, int, int]]:
        """(card, top, height) from the last layout."""
        arrangement = getattr(self._scroll, "last_arrangement", None)
        if arrangement is None:
            return []
        return [
            (p.widget, p.region.y, p.region.height)
            for p in arrangement.placements
            if isinstance(p.widget, FreezableTurn)
        ]

    def _distance(self, top: int, height: int) -> float:
        view_top = float(self._scroll.scroll_y)
        view_bottom = view_top + self._scroll.size.height
        return max(0.0, top - view_bottom, view_top - (top + height))

    def thaw_near(self) -> None:
        limit = self.THAW_WITHIN * max(1, self._scroll.size.height)
        for card, top, height in self._turns():
            if card.is_frozen and self._distance(top, height) <= limit:
                card.thaw()

    def thaw_all(self) -> None:
        for card, _top, _height in self._turns():
            card._settled_height = None
            card.thaw()

    def update(self) -> None:
        """Periodic pass: thaw what is needed, freeze what is far and settled."""
        scroll = self._scroll
        if not scroll.is_attached or scroll.size.height <= 0:
            return
        self.thaw_near()
        selecting = bool(getattr(scroll.screen, "selections", None))
        limit = self.FREEZE_BEYOND * scroll.size.height
        for card, top, height in self._turns():
            if card.is_frozen:
                if not card.can_freeze():
                    card.thaw()
                continue
            # The height must hold for a whole pass: contents still mounting
            # would freeze at the wrong size and make the chat jump later.
            settled = getattr(card, "_settled_height", None) == height
            card._settled_height = height
            if settled and not selecting and self._distance(top, height) > limit and card.can_freeze():
                card.freeze(height)
