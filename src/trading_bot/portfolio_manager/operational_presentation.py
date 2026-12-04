"""Native chart and provenance projections for the operating desktop."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from trading_bot.portfolio_manager.operational_composition import ResearchLineageDisplay


class EvidenceLineChart(QWidget):
    """A benchmark chart that only draws supplied, admitted samples."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setAccessibleName("Portfolio and benchmark evidence chart")
        self._labels: tuple[str, ...] = ()
        self._portfolio: tuple[float, ...] = ()
        self._benchmark: tuple[float, ...] = ()
        self._unavailable_reason = "No admitted portfolio and benchmark series."

    @property
    def available(self) -> bool:
        return len(self._portfolio) >= 2 and len(self._benchmark) == len(
            self._portfolio
        )

    def set_samples(
        self,
        samples: tuple[tuple[str, str, str], ...],
        *,
        unavailable_reason: str = "No admitted portfolio and benchmark series.",
    ) -> None:
        labels: list[str] = []
        portfolio: list[float] = []
        benchmark: list[float] = []
        for label, portfolio_text, benchmark_text in samples:
            try:
                portfolio_value = float(Decimal(portfolio_text))
                benchmark_value = float(Decimal(benchmark_text))
            except (InvalidOperation, ValueError, OverflowError):
                continue
            if not (-1e12 < portfolio_value < 1e12 and -1e12 < benchmark_value < 1e12):
                continue
            labels.append(label)
            portfolio.append(portfolio_value)
            benchmark.append(benchmark_value)
        self._labels = tuple(labels)
        self._portfolio = tuple(portfolio)
        self._benchmark = tuple(benchmark)
        self._unavailable_reason = unavailable_reason
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = self.rect().adjusted(22, 14, -18, -24)
        painter.setPen(QPen(self.palette().mid().color(), 1))
        painter.drawLine(area.bottomLeft(), area.bottomRight())
        painter.drawLine(area.topLeft(), area.bottomLeft())
        if not self.available:
            painter.setPen(self.palette().text().color())
            painter.drawText(
                QRectF(area),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._unavailable_reason,
            )
            return
        values = self._portfolio + self._benchmark
        low, high = min(values), max(values)
        if low == high:
            low -= 1.0
            high += 1.0
        spread = high - low
        count = len(self._portfolio)
        for series, color in (
            (self._portfolio, QColor("#167D8D")),
            (self._benchmark, QColor("#9A6B2F")),
        ):
            points = []
            for index, value in enumerate(series):
                x = area.left() + area.width() * index / (count - 1)
                y = area.bottom() - area.height() * (value - low) / spread
                points.append(QPointF(x, y))
            painter.setPen(QPen(color, 2.5))
            for first, second in zip(points[:-1], points[1:], strict=True):
                painter.drawLine(first, second)
        painter.setPen(self.palette().text().color())
        painter.drawText(area.bottomLeft() + QPointF(0, 18), self._labels[0])
        painter.drawText(area.bottomRight() + QPointF(-80, 18), self._labels[-1])


class AllocationChart(QWidget):
    """Descriptive bars from supplied current allocation weights."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(46)
        self.setAccessibleName("Current holdings allocation chart")
        self._rows: tuple[tuple[str, float], ...] = ()

    @property
    def available(self) -> bool:
        return bool(self._rows)

    def set_allocations(self, rows: tuple[tuple[str, str | None], ...]) -> None:
        parsed: list[tuple[str, float]] = []
        for symbol, weight in rows:
            if weight is None:
                continue
            try:
                value = float(Decimal(weight))
            except (InvalidOperation, ValueError, OverflowError):
                continue
            if value >= 0 and value < 1e6:
                parsed.append((symbol, value))
        self._rows = tuple(parsed)
        self.setMinimumHeight(max(46, 26 * len(parsed) + 12))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self._rows:
            painter.setPen(self.palette().text().color())
            painter.drawText(
                QRectF(self.rect().adjusted(10, 10, -10, -10)),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Allocation chart unavailable — no marked allocation weights were "
                "supplied.",
            )
            return
        maximum = max(value for _symbol, value in self._rows) or 1.0
        row_height = max(20, min(30, (self.height() - 12) // len(self._rows)))
        for index, (symbol, value) in enumerate(self._rows):
            y = 8 + index * row_height
            painter.setPen(self.palette().text().color())
            painter.drawText(8, y + 17, symbol)
            bar = QRectF(90, y + 4, max(0, self.width() - 160) * value / maximum, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#167D8D"))
            painter.drawRoundedRect(bar, 5, 5)
            painter.setPen(self.palette().text().color())
            painter.drawText(self.width() - 62, y + 17, f"{value:.1%}")


__all__ = [
    "AllocationChart",
    "EvidenceLineChart",
    "ResearchLineageDisplay",
]
