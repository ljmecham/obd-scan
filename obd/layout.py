"""Window layout helpers: scroll regions that fill the parent, and column counts.

Tk's canvas-in-window pattern leaves the inner frame at its requested width
unless the canvas Configure handler stretches that window. Without that bind,
a resized laptop window still shows a narrow band of content.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional


def gauge_columns(width: int, card: int = 240, minimum: int = 2, maximum: int = 6) -> int:
    """How many gauge cards fit across ``width`` pixels."""
    span = max(int(width), 1)
    return max(minimum, min(maximum, span // max(int(card), 1)))


def picker_columns(width: int, card: int = 260, minimum: int = 1, maximum: int = 4) -> int:
    """How many picker cards fit across ``width`` pixels."""
    span = max(int(width), 1)
    return max(minimum, min(maximum, span // max(int(card), 1)))


def wheel_steps(event) -> int:
    """Signed scroll steps from a MouseWheel, Button-4, or Button-5 event."""
    number = getattr(event, "num", None)
    if number == 4:
        return 1
    if number == 5:
        return -1
    delta = int(getattr(event, "delta", 0) or 0)
    if delta == 0:
        return 0
    if abs(delta) >= 120:
        return int(delta / 120)
    return 1 if delta > 0 else -1


def bind_mousewheel(widget: tk.Misc, canvas: tk.Canvas) -> None:
    """Scroll ``canvas`` when the pointer is over ``widget`` or its children."""

    def on_wheel(event) -> str:
        steps = wheel_steps(event)
        if steps:
            canvas.yview_scroll(-steps, "units")
        return "break"

    def bind_tree(node: tk.Misc) -> None:
        node.bind("<MouseWheel>", on_wheel, add="+")
        node.bind("<Button-4>", on_wheel, add="+")
        node.bind("<Button-5>", on_wheel, add="+")
        for child in node.winfo_children():
            bind_tree(child)

    bind_tree(widget)
    canvas.bind("<MouseWheel>", on_wheel, add="+")
    canvas.bind("<Button-4>", on_wheel, add="+")
    canvas.bind("<Button-5>", on_wheel, add="+")


class ScrollRegion:
    """A canvas that stretches its inner frame to the visible width and scrolls.

    Pack or grid ``self.frame`` (the outer holder). Put children in ``self.inner``.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        bg: str,
        stretch: bool = True,
        on_resize: Optional[Callable[[int], None]] = None,
    ):
        self.stretch = stretch
        self.on_resize = on_resize
        self.frame = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.frame, bg=bg, highlightthickness=0, bd=0)
        self.scroll = ttk.Scrollbar(self.frame, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", self._inner_configured)
        self.canvas.bind("<Configure>", self._canvas_configured)
        bind_mousewheel(self.inner, self.canvas)
        bind_mousewheel(self.canvas, self.canvas)

    def _inner_configured(self, _event=None) -> None:
        bbox = self.canvas.bbox("all")
        if bbox:
            self.canvas.configure(scrollregion=bbox)

    def _canvas_configured(self, event) -> None:
        width = max(int(event.width), 1)
        if self.stretch:
            self.canvas.itemconfigure(self.window, width=width)
        self._inner_configured()
        if self.on_resize:
            self.on_resize(width)

    def refresh_wheel(self) -> None:
        """Rebind the wheel after the inner frame's children change."""
        bind_mousewheel(self.inner, self.canvas)

    def scroll_to_top(self) -> None:
        self.canvas.yview_moveto(0)

    def inner_width(self) -> int:
        return max(self.canvas.winfo_width(), 1)

    def content_width(self) -> int:
        """Width of the inner frame after a stretch, or its requested width."""
        self.frame.update_idletasks()
        return max(self.inner.winfo_width(), 1)
