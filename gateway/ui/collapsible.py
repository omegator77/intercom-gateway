"""A section with a title that folds its content away. Folded, it says in one line what it holds."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from .style import muted


class CollapsibleBox(QFrame):
    toggled = Signal(bool)  # True = open

    def __init__(self, title: str, content: QWidget, expanded: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.StyledPanel)
        self.content = content
        self.header = QToolButton()
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.header.setStyleSheet("QToolButton { border: none; font-weight: 600; }")
        self.header.setCursor(Qt.PointingHandCursor)
        self.summary = QLabel()
        muted(self.summary)
        self.summary.setWordWrap(True)

        head = QHBoxLayout()
        head.addWidget(self.header)
        head.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        lay.addLayout(head)
        lay.addWidget(self.summary)
        lay.addWidget(content)

        self.header.setChecked(expanded)
        self.header.toggled.connect(self._apply)
        self._apply(expanded)

    def _apply(self, open_: bool) -> None:
        self.header.setArrowType(Qt.DownArrow if open_ else Qt.RightArrow)
        self.content.setVisible(open_)
        self.summary.setVisible(not open_ and bool(self.summary.text()))
        self.toggled.emit(open_)

    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, open_: bool) -> None:
        self.header.setChecked(open_)

    def set_summary(self, text: str) -> None:
        """What to show next to the title while folded."""
        self.summary.setText(text)
        self.summary.setVisible(not self.is_expanded() and bool(text))
