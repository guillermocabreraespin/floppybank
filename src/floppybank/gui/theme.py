"""Tema oscuro y colores semánticos de estados y regiones."""
from __future__ import annotations

from PySide6.QtGui import QColor

from ..analysis.bank import SlotState
from ..analysis.diagnostics import Severity
from ..analysis.structure import RegionKind
from ..core.partitions import SegmentKind

BG = "#14171c"
PANEL = "#1b1f26"
PANEL_ALT = "#222730"
BORDER = "#2e3440"
TEXT = "#e5e9f0"
MUTED = "#98a2b3"
ACCENT = "#4c9be8"
DANGER = "#e5534b"
WARNING = "#d9a441"
OK = "#4fb477"

SLOT_COLORS: dict[SlotState, str] = {
    SlotState.USED: "#4c9be8",
    SlotState.EMPTY: "#39424e",
    SlotState.DAMAGED: "#e5534b",
    SlotState.TERMINATOR: "#b07fe0",
    SlotState.BLANK: "#20252c",
    SlotState.UNKNOWN: "#d9a441",
}

REGION_COLORS: dict[RegionKind, str] = {
    RegionKind.BOOT: "#b07fe0",
    RegionKind.FAT: "#e08f4c",
    RegionKind.ROOT: "#d9c441",
    RegionKind.DATA: "#4c9be8",
    RegionKind.FREE: "#39424e",
    RegionKind.TAIL: "#6b5a44",
    RegionKind.META: "#4fb477",
    RegionKind.TERMINATOR: "#e5534b",
    RegionKind.BLANK: "#20252c",
    RegionKind.UNKNOWN: "#7a5f28",
    RegionKind.OUTSIDE: "#444",
}

SEGMENT_COLORS: dict[SegmentKind, str] = {
    SegmentKind.PARTITION: "#4c9be8",
    SegmentKind.FILESYSTEM: "#4fb477",
    SegmentKind.FREE: "#39424e",
    SegmentKind.HIDDEN: "#6b5a44",
    SegmentKind.UNKNOWN: "#7a5f28",
    SegmentKind.BANK: "#4fb477",
    SegmentKind.ORPHAN: "#d9a441",
    SegmentKind.REST: "#39424e",
}

#: Colores por sistema de ficheros, para distinguir particiones a simple vista.
FS_COLORS: dict[str, str] = {
    "FAT": "#4fb477", "FAT12": "#4fb477", "FAT16": "#4fb477", "FAT32": "#4fb477", "NTFS": "#4c9be8",
    "exFAT": "#3fb6b2", "ext4": "#b07fe0", "ext3": "#b07fe0", "ext2": "#b07fe0", "ISO 9660": "#e08f4c",
}

LEVEL_FRAMES = {"ok": "bannerOk", "warn": "banner", "bad": "bannerDanger"}

SEVERITY_COLORS: dict[Severity, str] = {
    Severity.INFO: MUTED,
    Severity.WARNING: WARNING,
    Severity.ERROR: DANGER,
    Severity.CRITICAL: "#ff6b6b",
}


def qcolor(value: str) -> QColor:
    return QColor(value)


STYLESHEET = f"""
* {{ font-size: 13px; color: {TEXT}; }}
QMainWindow, QDialog, QWidget#page {{ background: {BG}; }}
QWidget#nav {{ background: {PANEL}; border-right: 1px solid {BORDER}; }}
QPushButton#navButton {{
  background: transparent; border: none; text-align: left; padding: 10px 16px;
  color: {MUTED}; border-left: 3px solid transparent;
}}
QPushButton#navButton:hover {{ color: {TEXT}; background: {PANEL_ALT}; }}
QPushButton#navButton:checked {{ color: {TEXT}; background: {PANEL_ALT}; border-left: 3px solid {ACCENT}; }}
QLabel#appTitle {{ font-size: 16px; font-weight: 600; padding: 14px 16px 2px 16px; }}
QLabel#appSub {{ color: {MUTED}; font-size: 11px; padding: 0 16px 12px 16px; }}
QLabel#h1 {{ font-size: 20px; font-weight: 600; }}
QLabel#h2 {{ font-size: 14px; font-weight: 600; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#cardValue {{ font-size: 24px; font-weight: 600; }}
QFrame#card {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 6px; }}
QFrame#banner {{ background: #2b2518; border: 1px solid {WARNING}; border-radius: 6px; }}
QFrame#bannerOk {{ background: #17281f; border: 1px solid {OK}; border-radius: 6px; }}
QPushButton#taskButton {{
  background: {PANEL}; border: 1px solid {BORDER}; border-radius: 6px; padding: 16px; text-align: left; font-size: 14px;
}}
QPushButton#taskButton:hover {{ border-color: {ACCENT}; background: {PANEL_ALT}; }}
QListWidget#deviceList::item {{ padding: 10px; border-bottom: 1px solid {BORDER}; }}
QListWidget#deviceList::item:selected {{ background: #2c4f75; }}
QFrame#bannerDanger {{ background: #2e1b1b; border: 1px solid {DANGER}; border-radius: 6px; }}
QPushButton {{
  background: {PANEL_ALT}; border: 1px solid {BORDER}; border-radius: 4px; padding: 6px 12px;
}}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #5a6370; background: {PANEL}; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: #0b1320; font-weight: 600; }}
QPushButton#danger {{ background: {DANGER}; border-color: {DANGER}; color: #1a0b0b; font-weight: 600; }}
QPushButton#danger:disabled, QPushButton#primary:disabled {{ background: {PANEL}; color: #5a6370; border-color: {BORDER}; }}
QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit, QLineEdit, QSpinBox, QComboBox, QTextEdit {{
  background: {PANEL}; border: 1px solid {BORDER}; border-radius: 4px; selection-background-color: #2c4f75;
}}
QHeaderView::section {{
  background: {PANEL_ALT}; border: none; border-right: 1px solid {BORDER}; padding: 5px 8px; color: {MUTED};
}}
QHeaderView {{ background: {PANEL_ALT}; }}
QTableCornerButton::section {{ background: {PANEL_ALT}; border: none; }}
QAbstractScrollArea::corner {{ background: {PANEL}; }}
QTableWidget {{ gridline-color: {BORDER}; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 4px; }}
QTabBar::tab {{ background: {PANEL}; padding: 7px 14px; border: 1px solid {BORDER}; border-bottom: none; color: {MUTED}; }}
QTabBar::tab:selected {{ background: {PANEL_ALT}; color: {TEXT}; }}
QProgressBar {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 4px; text-align: center; height: 16px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {BORDER}; }}
QCheckBox::indicator {{ width: 15px; height: 15px; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; }}
QScrollBar:vertical {{ background: {PANEL}; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: {PANEL}; height: 10px; margin: 0; }}
QScrollBar::handle {{ background: {BORDER}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: #4a5568; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSpinBox::up-button, QSpinBox::down-button {{ background: {PANEL_ALT}; border: none; width: 16px; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 6px; margin-top: 10px; padding-top: 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {MUTED}; }}
QToolTip {{ background: {PANEL_ALT}; color: {TEXT}; border: 1px solid {BORDER}; }}
QSplitter::handle {{ background: {BORDER}; }}
"""


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024
    return f"{n} B"
