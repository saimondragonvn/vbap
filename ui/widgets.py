"""Reusable high-craft PyQt6 components for VBAP Studio."""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from ui.icons import make_icon
from ui.theme import ThemeTokens


def make_status_dot_pixmap(color_hex: str, size: int = 8, dpr: float = 2.0) -> QPixmap:
    px = max(1, int(round(size * dpr)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex))
    margin = dpr * 0.5
    painter.drawEllipse(int(margin), int(margin), int(px - 2 * margin), int(px - 2 * margin))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


class KpiPill(QFrame):
    """Compact header telemetry badge with SVG icon, muted label, and tabular mono value."""

    def __init__(self, icon_name: str, label: str, value: str, accent_value: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("KpiPill")
        self._icon_name = icon_name
        self._accent_value = accent_value

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 11, 5)
        lay.setSpacing(7)

        self.lbl_icon = QLabel()
        self.lbl_icon.setFixedSize(16, 16)
        self.lbl_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_icon)

        self.lbl_caption = QLabel(label)
        self.lbl_caption.setObjectName("KpiPillLabel")
        lay.addWidget(self.lbl_caption)

        self.lbl_value = QLabel(value)
        self.lbl_value.setObjectName("KpiPillValueAccent" if accent_value else "KpiPillValue")
        lay.addWidget(self.lbl_value)

    def set_value(self, text: str) -> None:
        self.lbl_value.setText(text)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        icon_color = tokens.accent if self._accent_value else tokens.info
        pm = make_icon(self._icon_name, icon_color, size=15).pixmap(15, 15)
        self.lbl_icon.setPixmap(pm)


class EmulatorChip(QPushButton):
    """Toggleable MuMu emulator pill with live status indicator dot (running vs stopped)."""

    def __init__(self, name: str, adb_port: int | None, is_started: bool, parent: QWidget | None = None):
        super().__init__(parent)
        self.instance_name = name
        self.adb_port = adb_port
        self.is_started = is_started

        self.setObjectName("EmulatorChip")
        self.setCheckable(True)
        self.setChecked(is_started)
        self.setEnabled(is_started)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if is_started else Qt.CursorShape.ForbiddenCursor
        )
        label = f"{name}  :{adb_port}" if is_started and adb_port else (name if is_started else f"{name} (Tắt)")
        self.setText(label)
        self.setToolTip(
            f"Máy ảo {name} đang chạy (ADB port {adb_port}). Bấm để bật/tắt chọn chạy macro."
            if is_started
            else f"Máy ảo {name} đang tắt — hãy mở trên MuMuPlayer rồi bấm Quét MuMu."
        )
        self.toggled.connect(self._refresh_dot)
        self._tokens: ThemeTokens | None = None

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._refresh_dot(self.isChecked())

    def _refresh_dot(self, checked: bool) -> None:
        if self._tokens is None:
            return
        if not self.is_started:
            dot_color = self._tokens.text_disabled
        elif checked:
            dot_color = self._tokens.accent
        else:
            dot_color = self._tokens.text_muted
        pm = make_status_dot_pixmap(dot_color, size=8)
        from PyQt6.QtGui import QIcon

        self.setIcon(QIcon(pm))


class SegmentedControl(QFrame):
    """Clean pill segmented radio group (replaces dated raw radio rows)."""

    value_changed = pyqtSignal(str)

    def __init__(self, options: list[tuple[str, str]], default: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SegmentGroup")
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        self._value = default

        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)

        for value, label in options:
            btn = QPushButton(label)
            btn.setObjectName("SegmentBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if value == default:
                btn.setChecked(True)
            btn.clicked.connect(lambda _chk, v=value: self._on_click(v))
            self._group.addButton(btn)
            self._buttons[value] = btn
            lay.addWidget(btn)

    def _on_click(self, value: str) -> None:
        if value != self._value:
            self._value = value
            self.value_changed.emit(value)

    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        if value in self._buttons:
            self._value = value
            self._buttons[value].setChecked(True)


class PasswordLineEdit(QWidget):
    """Password input with built-in show/hide SVG eye toggle (UI/UX Pro Max password-toggle)."""

    textChanged = pyqtSignal(str)

    def __init__(self, initial: str = "", placeholder: str = "Nhập mật khẩu...", parent: QWidget | None = None):
        super().__init__(parent)
        self._visible = False
        self._tokens: ThemeTokens | None = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.edit = QLineEdit(initial)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit.textChanged.connect(self.textChanged.emit)
        lay.addWidget(self.edit, 1)

        self.btn_eye = QPushButton()
        self.btn_eye.setObjectName("IconBtn")
        self.btn_eye.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_eye.setToolTip("Hiện / ẩn mật khẩu")
        self.btn_eye.setAccessibleName("Hiện hoặc ẩn mật khẩu")
        self.btn_eye.clicked.connect(self._toggle)
        lay.addWidget(self.btn_eye)

    def _toggle(self) -> None:
        self._visible = not self._visible
        self.edit.setEchoMode(
            QLineEdit.EchoMode.Normal if self._visible else QLineEdit.EchoMode.Password
        )
        self._refresh_icon()

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        color = self._tokens.text_secondary if self._tokens else "#94A3B8"
        self.btn_eye.setIcon(make_icon("eye-off" if self._visible else "eye", color, size=15))

    def text(self) -> str:
        return self.edit.text()

    def setText(self, val: str) -> None:
        self.edit.setText(val)


def make_step_badge(num_text: str) -> QLabel:
    lbl = QLabel(num_text)
    lbl.setObjectName("StepNum")
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return lbl


def classify_phase_style(phase: str, is_error: bool, is_done: bool, tokens: ThemeTokens) -> tuple[str, str, str]:
    """Return (prefix_symbol, fg_color, bg_color) so status is NEVER conveyed by color alone."""
    p = (phase or "").lower()
    if is_error or "lỗi" in p or "hủy" in p or "dừng" in p:
        if "dừng" in p:
            return "■", tokens.warning, tokens.warning_soft_bg
        return "✕", tokens.danger, tokens.danger_soft_bg
    if is_done or "xong" in p or "hoàn tất" in p or "sẵn sàng" in p or "đã điền" in p:
        return "✓", tokens.accent, tokens.accent_soft_bg
    if "nghỉ" in p or "chờ" in p or "kho" in p or "cooldown" in p:
        return "◷", tokens.warning, tokens.warning_soft_bg
    return "●", tokens.info, tokens.info_soft_bg


ROLE_PILL_FG = Qt.ItemDataRole.UserRole + 10
ROLE_PILL_BG = Qt.ItemDataRole.UserRole + 11
ROLE_PILL_BORDER = Qt.ItemDataRole.UserRole + 12


class StatusPillDelegate(QStyledItemDelegate):
    """Paints a crisp rounded semantic status pill inside the Live Telemetry Table."""

    def paint(self, painter: QPainter, option, index) -> None:
        fg_hex = index.data(ROLE_PILL_FG)
        bg_hex = index.data(ROLE_PILL_BG)
        bd_hex = index.data(ROLE_PILL_BORDER)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Preserve row selection background behind the pill
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())

        if fg_hex and bg_hex:
            font = index.data(Qt.ItemDataRole.FontRole) or option.font
            painter.setFont(font)
            fm = QFontMetrics(font)
            avail_w = max(40, option.rect.width() - 12)
            elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, avail_w - 16)
            pill_w = min(avail_w, fm.horizontalAdvance(elided) + 18)
            pill_h = min(option.rect.height() - 8, 24)
            x = option.rect.left() + 6
            y = option.rect.top() + (option.rect.height() - pill_h) // 2
            rect = QRectF(x, y, pill_w, pill_h)

            painter.setBrush(QColor(bg_hex))
            painter.setPen(QPen(QColor(bd_hex or fg_hex), 1.0))
            painter.drawRoundedRect(rect, 6.0, 6.0)

            painter.setPen(QColor(fg_hex))
            painter.drawText(rect.adjusted(8, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
            painter.restore()
            return

        painter.restore()
        super().paint(painter, option, index)


class PostEditorDialog(QDialog):
    """Modern modal editor for default_post.txt with live character/line stats and Escape close."""

    def __init__(self, initial_text: str, tokens: ThemeTokens, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Nội dung bài đăng VBAP (default_post.txt)")
        self.resize(600, 440)
        self.setModal(True)
        self.saved_text: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Chỉnh sửa nội dung bài đăng")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.lbl_stats = QLabel()
        self.lbl_stats.setObjectName("SummaryBadge")
        header.addWidget(self.lbl_stats)
        root.addLayout(header)

        hint = QLabel("Nội dung này sẽ được lưu vào default_post.txt và tự động đăng ở Pha 4 (Smart Macro).")
        hint.setObjectName("MutedHint")
        root.addWidget(hint)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("PostEditor")
        self.editor.setPlainText(initial_text)
        self.editor.textChanged.connect(self._update_stats)
        root.addWidget(self.editor, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)

        btn_cancel = QPushButton("Đóng")
        btn_cancel.setObjectName("GhostBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)

        btn_save = QPushButton("Lưu nội dung")
        btn_save.setObjectName("PrimaryCTA")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setIcon(make_icon("save", tokens.on_accent, size=15))
        btn_save.clicked.connect(self._on_save)
        footer.addWidget(btn_save)
        root.addLayout(footer)

        self._update_stats()

    def _update_stats(self) -> None:
        raw = self.editor.toPlainText().strip()
        lines = len([ln for ln in raw.splitlines() if ln.strip()]) if raw else 0
        self.lbl_stats.setText(f"{len(raw)} ký tự • {lines} dòng")

    def _on_save(self) -> None:
        self.saved_text = self.editor.toPlainText().strip()
        self.accept()
