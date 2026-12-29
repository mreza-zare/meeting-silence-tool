#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Desktop GUI for meeting-silence-tool.

A thin PyQt5 front-end: the user picks a folder, the GUI runs the existing
`silence_tool.py scan` command (showing live progress and log), and then shows
the central `reports/report.json` results. Scanning logic stays in the CLI.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from st_core import (  # noqa: E402
    DEFAULT_MIN_SILENCE, discover, find_bin, fmt_clock, fmt_clock_exact,
    fmt_hms, natural_key, parse_clock, physical_core_count, read_json,
)
from st_cut import _merge_cuts, unique_old_path  # noqa: E402
from st_i18n import (  # noqa: E402
    DEFAULT_LANG, LANG_LABELS, SUPPORTED_LANGS, fmt_duration_short,
    fmt_gap_label, is_rtl, normalize_lang, peak_level_info, t as tr_text,
)

from PyQt5.QtCore import QProcess, QProcessEnvironment, QSettings, Qt, QThread, QTimer, QUrl, pyqtSignal  # noqa: E402
from PyQt5.QtGui import QColor, QDesktopServices, QFont, QIcon, QPalette  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QSpinBox, QSplitter, QStackedWidget, QStyle,
    QStyledItemDelegate, QTabBar, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

SCRIPT = APP_DIR / "silence_tool.py"
REPORTS_DIR = APP_DIR / "reports"
REPORT_JSON = REPORTS_DIR / "report.json"
REPORT_HTML = REPORTS_DIR / "report.html"
ICON_PATH = APP_DIR / "app.ico"

MAX_CONCURRENT_CUTS = 2
MAX_CONCURRENT_VIDEO_CUTS = 1
DEFAULT_THEME = "dark"
THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0b1220", "surface": "#111827", "surface_alt": "#162032",
        "input_bg": "#1f2937", "border": "#334155", "border_soft": "#1f2937",
        "ink": "#e5e7eb", "muted": "#9ca3af", "stat_val": "#2dd4bf",
        "accent": "#0d9488", "accent_hover": "#14b8a6", "accent_press": "#0f766e",
        "accent_dis": "#1e3a38", "sel_bg": "#115e59", "sel_fg": "#ffffff",
        "btn_bg": "#1f2937", "btn_hover": "#334155", "btn_press": "#0f172a",
        "btn_dis_bg": "#111827", "btn_dis_fg": "#64748b",
        "danger_fg": "#f87171", "danger_border": "#7f1d1d", "danger_hover": "#450a0a",
        "play_fg": "#5eead4", "play_bg": "#042f2e", "play_border": "#115e59", "play_hover": "#115e59",
        "hdr_bg": "#1e293b", "hdr_fg": "#cbd5e1", "log_bg": "#020617", "log_fg": "#e2e8f0",
        "status_ok": "#4ade80", "status_warn": "#fbbf24", "status_mute": "#9ca3af",
        "peak_loud": "#f87171", "peak_quiet": "#34d399", "cut_fg": "#2dd4bf",
        "combo_bg": "#1e293b", "combo_fg": "#f1f5f9", "combo_hover_bg": "#115e59", "combo_hover_fg": "#ffffff",
    },
    "light": {
        "bg": "#f3f4f6", "surface": "#ffffff", "surface_alt": "#f9fafb",
        "input_bg": "#ffffff", "border": "#d1d5db", "border_soft": "#e5e7eb",
        "ink": "#111827", "muted": "#6b7280", "stat_val": "#0f766e",
        "accent": "#0f766e", "accent_hover": "#0d6861", "accent_press": "#0b5a54",
        "accent_dis": "#99c2bd", "sel_bg": "#ccfbf1", "sel_fg": "#111827",
        "btn_bg": "#ffffff", "btn_hover": "#f9fafb", "btn_press": "#f3f4f6",
        "btn_dis_bg": "#f3f4f6", "btn_dis_fg": "#9ca3af",
        "danger_fg": "#b91c1c", "danger_border": "#fecaca", "danger_hover": "#fef2f2",
        "play_fg": "#0f766e", "play_bg": "#f0fdfa", "play_border": "#99f6e4", "play_hover": "#ccfbf1",
        "hdr_bg": "#f9fafb", "hdr_fg": "#4b5563", "log_bg": "#0f172a", "log_fg": "#e2e8f0",
        "status_ok": "#15803d", "status_warn": "#b45309", "status_mute": "#6b7280",
        "peak_loud": "#b91c1c", "peak_quiet": "#047857", "cut_fg": "#0f766e",
        "combo_bg": "#ffffff", "combo_fg": "#111827", "combo_hover_bg": "#ccfbf1", "combo_hover_fg": "#111827",
    },
}


def _normalize_theme(theme: str | None) -> str:
    return theme if theme in THEMES else DEFAULT_THEME


def _build_style(theme: str) -> str:
    c = THEMES[_normalize_theme(theme)]
    return f"""
QWidget {{ font-family: "Segoe UI", "Tahoma"; font-size: 13px; color: {c['ink']}; }}
QWidget#root {{ background: {c['bg']}; }}
QDialog, QMessageBox {{ background: {c['surface']}; color: {c['ink']}; }}
QMessageBox QLabel {{ color: {c['ink']}; background: transparent; }}
QToolTip {{ background: {c['hdr_bg']}; color: {c['ink']}; border: 1px solid {c['border']}; padding: 4px 6px; }}
QMenu {{ background: {c['surface']}; color: {c['ink']}; border: 1px solid {c['border']}; }}
QMenu::item:selected {{ background: {c['sel_bg']}; color: {c['sel_fg']}; }}
QFrame#header {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0f766e, stop:1 #115e59); border-radius: 16px; }}
QLabel#title {{ color: #ffffff; font-size: 22px; font-weight: 800; background: transparent; }}
QLabel#subtitle {{ color: rgba(255,255,255,0.9); font-size: 12.5px; background: transparent; }}
QLabel#langLabel {{ color: rgba(255,255,255,0.92); font-size: 12px; background: transparent; }}
QComboBox#langCombo {{ background: rgba(255,255,255,0.16); color: #ffffff; border: 1px solid rgba(255,255,255,0.35); border-radius: 8px; padding: 4px 10px; min-width: 96px; }}
QComboBox#langCombo:hover {{ background: rgba(255,255,255,0.24); }}
QComboBox#langCombo::drop-down {{ border: none; width: 18px; }}
QComboBox#langCombo:disabled {{ color: rgba(255,255,255,0.6); }}
QPushButton#themeBtn {{ background: rgba(255,255,255,0.16); color: #ffffff; border: 1px solid rgba(255,255,255,0.35); border-radius: 8px; padding: 4px 10px; font-size: 12px; }}
QPushButton#themeBtn:hover {{ background: rgba(255,255,255,0.26); }}
QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border_soft']}; border-radius: 14px; }}
QFrame#stat {{ background: {c['surface']}; border: 1px solid {c['border_soft']}; border-radius: 12px; }}
QLabel#statKey {{ color: {c['muted']}; font-size: 12px; background: transparent; }}
QLabel#statVal {{ color: {c['stat_val']}; font-size: 19px; font-weight: 800; background: transparent; }}
QLabel#muted {{ color: {c['muted']}; font-size: 12px; background: transparent; }}
QLabel#sectionTitle {{ font-weight: 700; font-size: 13.5px; color: {c['ink']}; background: transparent; }}
QLabel#emptyState {{ color: {c['muted']}; font-size: 13.5px; padding: 24px; background: transparent; }}
QLineEdit {{ background: {c['input_bg']}; color: {c['ink']}; border: 1px solid {c['border']}; border-radius: 9px; padding: 7px 10px; selection-background-color: {c['accent']}; }}
QLineEdit:focus {{ border-color: {c['accent_hover']}; }}
QLineEdit:disabled {{ background: {c['bg']}; color: {c['muted']}; }}
QSpinBox {{ background: {c['input_bg']}; color: {c['ink']}; border: 1px solid {c['border']}; border-radius: 9px; padding: 6px 8px; min-width: 92px; }}
QSpinBox:focus {{ border-color: {c['accent_hover']}; }}
QPushButton {{ background: {c['btn_bg']}; border: 1px solid {c['border']}; border-radius: 9px; padding: 7px 14px; color: {c['ink']}; }}
QPushButton:hover {{ background: {c['btn_hover']}; }}
QPushButton:pressed {{ background: {c['btn_press']}; }}
QPushButton:disabled {{ color: {c['btn_dis_fg']}; background: {c['btn_dis_bg']}; border-color: {c['border_soft']}; }}
QPushButton#primary {{ background: {c['accent']}; color: #ffffff; border: none; font-weight: 700; padding: 8px 24px; }}
QPushButton#primary:hover {{ background: {c['accent_hover']}; }}
QPushButton#primary:pressed {{ background: {c['accent_press']}; }}
QPushButton#primary:disabled {{ background: {c['accent_dis']}; color: {c['btn_dis_fg']}; }}
QPushButton#danger {{ color: {c['danger_fg']}; border-color: {c['danger_border']}; }}
QPushButton#danger:hover {{ background: {c['danger_hover']}; }}
QPushButton#danger:disabled {{ color: {c['btn_dis_fg']}; border-color: {c['border_soft']}; background: {c['btn_dis_bg']}; }}
QPushButton#playBtn {{ padding: 2px 10px; border-radius: 7px; color: {c['play_fg']}; background: {c['play_bg']}; border: 1px solid {c['play_border']}; font-weight: 700; }}
QPushButton#playBtn:hover {{ background: {c['play_hover']}; }}
QProgressBar {{ border: none; background: {c['border_soft']}; border-radius: 6px; min-height: 12px; max-height: 12px; }}
QProgressBar::chunk {{ background: {c['accent_hover']}; border-radius: 6px; }}
QTabWidget::pane {{ border: 1px solid {c['border_soft']}; border-radius: 12px; background: {c['surface']}; top: -1px; }}
QTabBar {{ border: none; background: transparent; }}
QTabBar::tab {{ padding: 8px 0px; margin-right: 4px; border: 1px solid transparent; border-top-left-radius: 8px; border-top-right-radius: 8px; color: {c['muted']}; background: transparent; font-weight: 700; }}
QTabBar::tab:hover {{ color: {c['stat_val']}; }}
QTabBar::tab:selected {{ background: {c['surface']}; border-color: {c['border_soft']}; border-bottom-color: {c['surface']}; color: {c['stat_val']}; }}
QTableWidget {{ background: {c['surface']}; color: {c['ink']}; border: none; gridline-color: {c['border_soft']}; alternate-background-color: {c['surface_alt']}; selection-background-color: {c['sel_bg']}; selection-color: {c['sel_fg']}; outline: 0; }}
QTableWidget::item {{ padding: 4px 6px; color: {c['ink']}; }}
QTableWidget::indicator {{ width: 16px; height: 16px; border: 1px solid {c['border']}; border-radius: 4px; background: {c['input_bg']}; }}
QTableWidget::indicator:checked {{ background: {c['accent']}; border-color: {c['accent_hover']}; }}
QHeaderView::section {{ background: {c['hdr_bg']}; border: none; border-bottom: 1px solid {c['border_soft']}; padding: 7px 8px; font-weight: 700; color: {c['hdr_fg']}; }}
QPlainTextEdit {{ border: none; background: {c['log_bg']}; color: {c['log_fg']}; font-family: Consolas, "Courier New", monospace; font-size: 12px; padding: 8px; selection-background-color: {c['accent']}; }}
QCheckBox {{ spacing: 6px; color: {c['ink']}; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {c['border']}; border-radius: 4px; background: {c['input_bg']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent_hover']}; }}
QSplitter::handle {{ background: {c['bg']}; height: 8px; }}
QScrollBar:vertical {{ background: {c['surface']}; width: 10px; border: none; }}
QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 5px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
"""


class _PaddedTabBar(QTabBar):
    """Size tabs from the real shaped text width so Qt5 QSS never clips bold or RTL labels."""
    def tabSizeHint(self, index: int):
        sz = super().tabSizeHint(index)
        text = self.tabText(index)
        w = self.fontMetrics().horizontalAdvance(text) + 44
        sz.setWidth(max(sz.width(), w, 96))
        sz.setHeight(max(sz.height(), 36))
        return sz


class _ComboPopupDelegate(QStyledItemDelegate):
    """Paint popup items explicitly so QComboBox header stylesheet color never bleeds into options."""
    def __init__(self, theme_getter, parent=None):
        super().__init__(parent)
        self._get_theme = theme_getter

    def paint(self, painter, option, index) -> None:
        c = THEMES[_normalize_theme(self._get_theme())]
        selected = bool(option.state & (QStyle.State_Selected | QStyle.State_MouseOver))
        bg = QColor(c["combo_hover_bg"] if selected else c["combo_bg"])
        fg = QColor(c["combo_hover_fg"] if selected else c["combo_fg"])
        painter.save()
        painter.fillRect(option.rect, bg)
        painter.setPen(fg)
        painter.setFont(option.font)
        text = str(index.data(Qt.DisplayRole) or "")
        painter.drawText(option.rect.adjusted(10, 0, -10, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
        painter.restore()


def _is_under(path: str, folder: str) -> bool:
    """True if `path` is `folder` or inside it (case-insensitive on Windows)."""
    if not path or not folder:
        return False
    try:
        p = os.path.normcase(os.path.normpath(os.path.abspath(path)))
        f = os.path.normcase(os.path.normpath(os.path.abspath(folder)))
    except (OSError, ValueError):
        return False
    if p == f:
        return True
    return p.startswith(f.rstrip("\\/") + os.sep)


def peak_label(peak, lang: str = DEFAULT_LANG, mean=None) -> str:
    cls, label = peak_level_info(peak, lang, mean)
    if not cls:
        return label
    warn = " ⚠" if cls == "loud" else ""
    if mean is not None:
        db = f"avg {float(mean):.0f} / pk {float(peak):.0f} dB"
    else:
        db = f"{float(peak):.0f} dB"
    if is_rtl(lang):
        return f"{label}{warn} · \u200e{db}\u200e"
    return f"{label}{warn} · {db}"


# ---------------------------------------------------------------- playback
_VLC_CACHE: str | None = None


def _candidate_exe(cands, names: tuple[str, ...]) -> str | None:
    for c in cands:
        if not c:
            continue
        p = Path(str(c).strip().strip('"'))
        if p.is_file():
            return str(p)
        if p.is_dir():
            for n in names:
                q = p / n
                if q.is_file():
                    return str(q)
    return None


def _windows_registry_vlc_candidates() -> list[str]:
    """VLC paths recorded by its Windows installer (InstallDir, App Paths)."""
    cands: list[str] = []
    try:
        import winreg
    except ImportError:
        return cands
    for root, sub in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VideoLAN\VLC"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\VideoLAN\VLC"),
        (winreg.HKEY_CURRENT_USER, r"Software\VideoLAN\VLC"),
    ):
        try:
            with winreg.OpenKey(root, sub) as key:
                for name in ("InstallDir", ""):
                    try:
                        val, _ = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    if isinstance(val, str) and val.strip():
                        cands.append(val)
        except OSError:
            pass
    app_paths = r"Microsoft\Windows\CurrentVersion\App Paths\vlc.exe"
    for root, sub in (
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + app_paths),
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + app_paths),
        (winreg.HKEY_CURRENT_USER, "Software\\" + app_paths),
    ):
        try:
            with winreg.OpenKey(root, sub) as key:
                for name in ("", "Path"):
                    try:
                        val, _ = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    if isinstance(val, str) and val.strip():
                        cands.append(val)
        except OSError:
            pass
    return cands


def _windows_drive_vlc_candidates() -> list[str]:
    """VLC folders on fixed drives (portable or relocated installs)."""
    cands: list[str] = []
    try:
        import ctypes
        get_type = ctypes.windll.kernel32.GetDriveTypeW
        get_type.argtypes = [ctypes.c_wchar_p]
        get_type.restype = ctypes.c_uint
    except Exception:
        return cands
    for code in range(ord("C"), ord("Z") + 1):
        root = f"{chr(code)}:\\"
        try:
            if get_type(root) != 3:  # DRIVE_FIXED
                continue
        except Exception:
            continue
        cands.extend((
            os.path.join(root, "VLC"),
            os.path.join(root, "VideoLAN", "VLC"),
            os.path.join(root, "Program Files", "VideoLAN", "VLC"),
            os.path.join(root, "Program Files (x86)", "VideoLAN", "VLC"),
        ))
    return cands


def resolve_vlc() -> str | None:
    """Locate vlc.exe: env override, PATH, registry, common install dirs, drive roots (cached)."""
    global _VLC_CACHE
    if _VLC_CACHE and Path(_VLC_CACHE).is_file():
        return _VLC_CACHE
    cands = [os.environ.get("VLC_PATH") or os.environ.get("MEETING_SILENCE_VLC") or "",
             shutil.which("vlc") or ""]
    if os.name == "nt":
        cands += _windows_registry_vlc_candidates()
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                     os.environ.get("LOCALAPPDATA")):
            if base:
                cands.append(os.path.join(base, "VideoLAN", "VLC", "vlc.exe"))
        cands += _windows_drive_vlc_candidates()
    elif sys.platform == "darwin":
        cands.append("/Applications/VLC.app/Contents/MacOS/VLC")
    found = _candidate_exe(cands, ("vlc.exe", "vlc"))
    _VLC_CACHE = found
    return found


def resolve_ffplay() -> str | None:
    cands = [os.environ.get("FFPLAY") or "", shutil.which("ffplay") or ""]
    try:
        ffmpeg = find_bin("ffmpeg")
        cands.append(str(Path(ffmpeg).with_name("ffplay.exe" if os.name == "nt" else "ffplay")))
    except Exception:
        pass
    return _candidate_exe(cands, ("ffplay.exe", "ffplay"))


def build_player_command(player: tuple[str, str], path: str, start: float) -> list[str] | None:
    """Build the command line that starts `path` exactly at `start` seconds."""
    kind, exe = player
    t = max(0.0, float(start))
    if kind == "vlc":
        cmd = [exe, f"--start-time={t:.3f}", path]
        # VLC's default `es` demuxer seeks by the first MP3 frame's bitrate
        # (a 64 kbps Info header on a 128 kbps CBR file lands at 0.5x time).
        if Path(path).suffix.lower() == ".mp3":
            cmd.append(":demux=avformat")
        return cmd
    if kind == "ffplay":
        return [exe, "-hide_banner", "-loglevel", "error", "-autoexit",
                "-ss", f"{t:.3f}", "-i", path]
    return None


def _spawn(cmd: list[str]) -> bool:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags)
        return True
    except OSError:
        return False


def launch_player(path: str, start: float) -> tuple[bool, str, bool]:
    """Play `path` from `start` seconds.

    Returns (started, player_label, exact_start). VLC is preferred: it starts
    at `start` and has a seek bar, time display and progress controls. Without
    VLC the OS default player is tried (starts at the beginning;
    exact_start=False), and ffplay is the last resort (exact start, keyboard
    seeking only).
    """
    vlc = resolve_vlc()
    if vlc:
        cmd = build_player_command(("vlc", vlc), path, start)
        if cmd and _spawn(cmd):
            return True, "VLC", True
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        return True, "", False
    except Exception:
        pass
    ffplay = resolve_ffplay()
    if ffplay:
        cmd = build_player_command(("ffplay", ffplay), path, start)
        if cmd and _spawn(cmd):
            return True, "ffplay", True
    return False, "", False


class _GapRangeDialog(QDialog):
    """Dialog for manually shortening or lengthening a gap's cut range."""

    def __init__(
        self,
        parent,
        *,
        name: str,
        gap_index: int,
        duration: float,
        det_start: float,
        det_end: float,
        cur_start: float,
        cur_end: float,
        tr,
        lang: str,
        theme: str,
    ):
        super().__init__(parent)
        self._tr = tr
        self._lang = lang
        self._duration = max(0.0, float(duration))
        self._colors = THEMES[_normalize_theme(theme)]
        self.result_range: tuple[float, float] | None = None
        self.reset_requested = False

        self.setWindowTitle(tr("dlg_edit_gap_title", i=gap_index))
        self.setModal(True)
        self.setMinimumWidth(420)
        self.setLayoutDirection(Qt.RightToLeft if is_rtl(lang) else Qt.LeftToRight)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        info_lbl = QLabel(tr("dlg_edit_gap_info", name=name, dur=fmt_clock(self._duration)))
        info_lbl.setWordWrap(True)
        lay.addWidget(info_lbl)

        det_range = f"{fmt_clock_exact(det_start)} – {fmt_clock_exact(det_end)}"
        if is_rtl(lang):
            # Use LRE/PDF so Qt5 keeps "start – end" ordered left-to-right inside RTL text.
            det_range = f"\u202a{det_range}\u202c"
        det_lbl = QLabel(tr("dlg_edit_gap_detected", range=det_range))
        det_lbl.setObjectName("muted")
        lay.addWidget(det_lbl)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        self.start_edit = self._add_bound_row(grid, 0, tr("dlg_edit_gap_start"), cur_start)
        self.end_edit = self._add_bound_row(grid, 2, tr("dlg_edit_gap_end"), cur_end)
        lay.addLayout(grid)

        self.preview_lbl = QLabel("")
        self.preview_lbl.setWordWrap(True)
        lay.addWidget(self.preview_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.reset_btn = QPushButton(tr("dlg_edit_gap_reset"))
        self.reset_btn.clicked.connect(self._on_reset)
        btn_row.addWidget(self.reset_btn)
        btn_row.addStretch(1)
        cancel_btn = QPushButton(tr("dlg_edit_gap_cancel"))
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        self.save_btn = QPushButton(tr("dlg_edit_gap_save"))
        self.save_btn.setObjectName("primary")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(self.save_btn)
        lay.addLayout(btn_row)

        self.start_edit.textChanged.connect(self._validate)
        self.end_edit.textChanged.connect(self._validate)
        self._validate()

    def _add_bound_row(self, grid: QGridLayout, grid_row: int, label: str, initial: float) -> QLineEdit:
        lbl = QLabel(label)
        grid.addWidget(lbl, grid_row, 0)
        edit = QLineEdit(fmt_clock_exact(initial))
        edit.setLayoutDirection(Qt.LeftToRight)
        edit.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        grid.addWidget(edit, grid_row, 1)

        nudge_box = QWidget()
        nudge_box.setLayoutDirection(Qt.LeftToRight)
        nudge = QHBoxLayout(nudge_box)
        nudge.setContentsMargins(0, 0, 0, 4)
        nudge.setSpacing(6)
        for delta in (-60, -10, 10, 60):
            txt = f"+{delta}s" if delta > 0 else f"{delta}s"
            b = QPushButton(txt)
            b.setMinimumWidth(52)
            b.clicked.connect(lambda _=False, ed=edit, d=delta: self._nudge(ed, d))
            nudge.addWidget(b)
        nudge.addStretch(1)
        grid.addWidget(nudge_box, grid_row + 1, 1)
        return edit

    def _nudge(self, edit: QLineEdit, delta: int) -> None:
        try:
            cur = parse_clock(edit.text())
        except ValueError:
            return
        new_val = min(self._duration, max(0.0, cur + delta))
        edit.setText(fmt_clock_exact(new_val))

    def _validate(self) -> tuple[float, float] | None:
        try:
            s = parse_clock(self.start_edit.text())
            e = parse_clock(self.end_edit.text())
        except ValueError:
            self._set_error(self._tr("dlg_edit_gap_err_fmt"))
            return None
        if s < 0 or e > self._duration + 0.05:
            self._set_error(self._tr("dlg_edit_gap_err_bounds", dur=fmt_clock_exact(self._duration)))
            return None
        s = max(0.0, s)
        e = min(self._duration, e)
        if s >= e:
            self._set_error(self._tr("dlg_edit_gap_err_order"))
            return None
        if e - s < 0.2:
            self._set_error(self._tr("dlg_edit_gap_err_short"))
            return None
        self.preview_lbl.setStyleSheet(f"color: {self._colors['cut_fg']}; font-weight: 600;")
        self.preview_lbl.setText(self._tr("dlg_edit_gap_preview", dur=fmt_hms(e - s)))
        self.save_btn.setEnabled(True)
        return (round(s, 3), round(e, 3))

    def _set_error(self, msg: str) -> None:
        self.preview_lbl.setStyleSheet(f"color: {self._colors['danger_fg']}; font-weight: 600;")
        self.preview_lbl.setText(msg)
        self.save_btn.setEnabled(False)

    def _on_reset(self) -> None:
        self.reset_requested = True
        self.result_range = None
        self.accept()

    def _on_save(self) -> None:
        res = self._validate()
        if res is None:
            return
        self.result_range = res
        self.accept()


def _safe_rel_dir(full: str, folder: str) -> str:
    if not folder:
        return ""
    try:
        return os.path.dirname(os.path.relpath(full, folder))
    except ValueError:
        return os.path.dirname(full)


class _DiscoverThread(QThread):
    """Run folder discovery off the UI thread so large or network drives stay responsive."""
    done = pyqtSignal(int, str, list)

    def __init__(self, token: int, folder: str, follow_shortcuts: bool = True, parent=None):
        super().__init__(parent)
        self.token = token
        self.folder = folder
        self.follow_shortcuts = bool(follow_shortcuts)

    def run(self) -> None:
        try:
            files = (
                [str(p) for p in discover([self.folder], follow_shortcuts=self.follow_shortcuts)]
                if self.folder and Path(self.folder).is_dir() else []
            )
        except Exception:
            files = []
        self.done.emit(self.token, self.folder, files)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("MeetingSilenceTool", "MeetingSilenceTool")
        self.lang = normalize_lang(self.settings.value("language", DEFAULT_LANG))
        self.theme = _normalize_theme(self.settings.value("theme", DEFAULT_THEME))
        self.proc: QProcess | None = None
        self.proc_mode: str | None = None  # "scan" or "cut" while a child process runs
        self.running = False
        self.cancelling = False
        self.out_buf = ""
        self.report: dict | None = None
        self._paths_file: str | None = None
        self._cut_queue: list[dict] = []
        self._cut_jobs: dict[str, dict] = {}
        self._report_proc: QProcess | None = None
        self._report_dirty = False
        self._report_params: tuple[float, float, float | None, str] | None = None
        self._cut_batch_total = 0
        self._cut_batch_ok = 0
        self._cut_batch_failed = 0
        self._cut_last_ok_target = ""
        self._cut_last_delete_old = False
        self._cut_last_exit_code = 0
        self._just_cut_keys: set[str] = set()
        self._gap_overrides: dict[str, dict[int, tuple[float, float]]] = {}
        self._discover_token = 0
        self._discover_threads: list[_DiscoverThread] = []
        self._report_sig: tuple[int, int] | None = None

        self.setWindowTitle(self._tr("app_title"))
        if ICON_PATH.is_file():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setAcceptDrops(True)
        self.setMinimumSize(900, 640)
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(max(900, min(1160, avail.width() - 80)),
                        max(640, min(860, avail.height() - 80)))
        else:
            self.resize(1100, 800)

        self._build_ui()
        self._apply_direction()
        self._apply_theme()
        self._restore_settings()
        # Poll report.json signature so atomic os.replace updates from MCP/CLI always refresh.
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(2000)
        self._watch_timer.timeout.connect(self._poll_report_changes)
        self._watch_timer.start()
        self.load_report(sync_spin=True)

    def _color(self, key: str) -> QColor:
        return QColor(THEMES[self.theme][key])

    def _toggle_theme(self) -> None:
        self.theme = "light" if self.theme == "dark" else "dark"
        self.settings.setValue("theme", self.theme)
        self._apply_theme()

    def _apply_theme(self) -> None:
        c = THEMES[self.theme]
        app = QApplication.instance()
        if app is not None:
            app_pal = app.palette()
            app_pal.setColor(QPalette.Window, QColor(c["surface"]))
            app_pal.setColor(QPalette.WindowText, QColor(c["ink"]))
            app_pal.setColor(QPalette.Base, QColor(c["input_bg"]))
            app_pal.setColor(QPalette.AlternateBase, QColor(c["surface_alt"]))
            app_pal.setColor(QPalette.Text, QColor(c["ink"]))
            app_pal.setColor(QPalette.Button, QColor(c["btn_bg"]))
            app_pal.setColor(QPalette.ButtonText, QColor(c["ink"]))
            app_pal.setColor(QPalette.ToolTipBase, QColor(c["hdr_bg"]))
            app_pal.setColor(QPalette.ToolTipText, QColor(c["ink"]))
            app_pal.setColor(QPalette.Highlight, QColor(c["sel_bg"]))
            app_pal.setColor(QPalette.HighlightedText, QColor(c["sel_fg"]))
            app.setPalette(app_pal)
            app.setStyleSheet(_build_style(self.theme))
        if hasattr(self, "theme_btn"):
            key = "gui_theme_light" if self.theme == "dark" else "gui_theme_dark"
            self.theme_btn.setText(self._tr(key))
            self.theme_btn.setToolTip(self._tr("gui_theme_tip"))
        if hasattr(self, "lang_combo"):
            view = self.lang_combo.view()
            pal = view.palette()
            pal.setColor(QPalette.Base, QColor(c["combo_bg"]))
            pal.setColor(QPalette.Window, QColor(c["combo_bg"]))
            pal.setColor(QPalette.Text, QColor(c["combo_fg"]))
            pal.setColor(QPalette.WindowText, QColor(c["combo_fg"]))
            pal.setColor(QPalette.Highlight, QColor(c["combo_hover_bg"]))
            pal.setColor(QPalette.HighlightedText, QColor(c["combo_hover_fg"]))
            view.setPalette(pal)
            view.setStyleSheet(
                f"background-color: {c['combo_bg']}; color: {c['combo_fg']}; "
                f"border: 1px solid {c['border']}; outline: 0;"
            )
            parent = view.parentWidget()
            if parent is not None and isinstance(parent, QFrame):
                parent.setStyleSheet(
                    f"background-color: {c['combo_bg']}; border: 1px solid {c['border']};"
                )
            for i in range(self.lang_combo.count()):
                self.lang_combo.setItemData(i, QColor(c["combo_fg"]), Qt.ForegroundRole)
                self.lang_combo.setItemData(i, QColor(c["combo_bg"]), Qt.BackgroundRole)
        self._recolor_tables()

    def _recolor_tables(self) -> None:
        if not hasattr(self, "input_table"):
            return
        for r in range(self.input_table.rowCount()):
            sub = self.input_table.item(r, 2)
            if sub is not None:
                sub.setForeground(self._color("muted"))
        for r in range(self.files_table.rowCount()):
            st_it = self.files_table.item(r, 0)
            f = st_it.data(Qt.UserRole) if st_it is not None else None
            if st_it is not None and isinstance(f, dict):
                status = str(f.get("status", ""))
                if status == "ok":
                    st_it.setForeground(self._color("status_ok"))
                elif status == "no_speech":
                    st_it.setForeground(self._color("status_warn"))
                else:
                    st_it.setForeground(self._color("status_mute"))
            folder_it = self.files_table.item(r, 2)
            if folder_it is not None:
                folder_it.setForeground(self._color("muted"))
            cut_it = self.files_table.item(r, 4)
            if cut_it is not None and cut_it.text() != "—":
                cut_it.setForeground(self._color("cut_fg"))
        cur = self._current_gap_file()
        notes = list((cur or {}).get("notes") or [])
        for r in range(self.gaps_table.rowCount()):
            pk_it = self.gaps_table.item(r, 6)
            if pk_it is not None and r < len(notes):
                cls, _ = peak_level_info(notes[r].get("peak_db"), self.lang, notes[r].get("mean_db"))
                if cls == "loud":
                    pk_it.setForeground(self._color("peak_loud"))
                elif cls == "quiet":
                    pk_it.setForeground(self._color("peak_quiet"))
                else:
                    pk_it.setForeground(self._color("ink"))

    def _tr(self, key: str, **kwargs) -> str:
        return tr_text(key, self.lang, **kwargs)

    def _wrap_ltr(self, text: str) -> str:
        return ("\u200e" + text) if is_rtl(self.lang) else text

    def _status_text(self, status: str) -> str:
        if status in ("ok", "no_silence", "no_speech"):
            return self._tr(f"status_{status}")
        return status

    def _apply_direction(self) -> None:
        direction = Qt.RightToLeft if is_rtl(self.lang) else Qt.LeftToRight
        app = QApplication.instance()
        if app is not None:
            app.setLayoutDirection(direction)
        self.setLayoutDirection(direction)
        # File paths and CLI output are always LTR regardless of UI language.
        if hasattr(self, "path_edit"):
            self.path_edit.setLayoutDirection(Qt.LeftToRight)
            self.path_edit.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        if hasattr(self, "log"):
            self.log.setLayoutDirection(Qt.LeftToRight)

    def _on_language_changed(self, _index: int) -> None:
        if self.running:
            return
        code = normalize_lang(self.lang_combo.currentData())
        if code == self.lang:
            return
        self.lang = code
        self.settings.setValue("language", code)
        self._apply_direction()
        self._retranslate_ui()

    def _retranslate_ui(self) -> None:
        self.setWindowTitle(self._tr("app_title"))
        self.title_label.setText(self._tr("app_title"))
        self.subtitle_label.setText(self._tr("app_subtitle"))
        self.lang_label.setText(self._tr("gui_lang_label"))
        self.theme_btn.setText(self._tr("gui_theme_light" if self.theme == "dark" else "gui_theme_dark"))
        self.theme_btn.setToolTip(self._tr("gui_theme_tip"))
        self.folder_label.setText(self._tr("gui_folder_label"))
        self.path_edit.setPlaceholderText(self._tr("gui_folder_placeholder"))
        self.browse_btn.setText(self._tr("gui_browse"))
        self.min_silence_label.setText(self._tr("gui_min_silence"))
        self.spin_min.setSuffix(self._tr("gui_min_suffix"))
        self.spin_min.setToolTip(self._tr("gui_min_tooltip"))
        self.min_hint_label.setText(self._tr("gui_min_hint"))
        self.stop_btn.setText(self._tr("gui_stop"))
        self.start_btn.setText(self._tr("gui_start"))
        self.tabs.setTabText(0, self._tr("gui_tab_inputs"))
        self.tabs.setTabText(1, self._tr("gui_tab_results"))
        self.tabs.setTabText(2, self._tr("gui_tab_log"))
        self.select_all_btn.setText(self._tr("gui_select_all"))
        self.select_all_btn.setToolTip(self._tr("gui_select_all_tip"))
        self.select_none_btn.setText(self._tr("gui_select_none"))
        self.select_none_btn.setToolTip(self._tr("gui_select_none_tip"))
        self.follow_shortcuts_cb.setText(self._tr("gui_follow_shortcuts"))
        self.follow_shortcuts_cb.setToolTip(self._tr("gui_follow_shortcuts_tip"))
        self.input_table.setHorizontalHeaderLabels([
            self._tr("gui_input_col_sel"), self._tr("gui_input_col_name"), self._tr("gui_input_col_sub"),
        ])
        self.key_files.setText(self._tr("gui_stat_files"))
        self.key_duration.setText(self._tr("gui_stat_duration"))
        self.key_cut.setText(self._tr("gui_stat_cut"))
        self.key_ok.setText(self._tr("gui_stat_ok"))
        self.folder_only_cb.setText(self._tr("gui_folder_only"))
        self.folder_only_cb.setToolTip(self._tr("gui_folder_only_tip"))
        self.show_all_cb.setText(self._tr("gui_show_all"))
        self.open_report_btn.setText(self._tr("gui_open_report"))
        self.open_dir_btn.setText(self._tr("gui_open_dir"))
        self.files_table.setHorizontalHeaderLabels([
            self._tr("gui_files_col_status"), self._tr("gui_files_col_name"),
            self._tr("gui_files_col_folder"), self._tr("gui_files_col_dur"),
            self._tr("gui_files_col_cut"), self._tr("gui_files_col_count"),
        ])
        self.remove_gaps_btn.setText(self._tr("gui_remove_gaps"))
        self.remove_gaps_btn.setToolTip(self._tr("gui_remove_gaps_tip"))
        self.edit_gap_btn.setText(self._tr("gui_edit_gap"))
        self.edit_gap_btn.setToolTip(self._tr("gui_edit_gap_tip"))
        self.keep_old_cb.setText(self._tr("gui_keep_old"))
        self.keep_old_cb.setToolTip(self._tr("gui_keep_old_tip"))
        self.gaps_table.setHorizontalHeaderLabels([
            self._tr("gui_gaps_col_sel"), "#", self._tr("gui_gaps_col_start"),
            self._tr("gui_gaps_col_end"), self._tr("gui_gaps_col_len"),
            self._tr("gui_gaps_col_cut"), self._tr("gui_gaps_col_peak"),
            self._tr("gui_gaps_col_play"),
        ])
        self.log_desc_label.setText(self._tr("gui_log_desc"))
        self.log.setPlaceholderText(self._tr("gui_log_placeholder"))

        folder = self.path_edit.text().strip()
        row_count = self.input_table.rowCount()
        if row_count > 0:
            # Refresh text/BiDi marks in place so checked input files are never reset.
            self.input_table.blockSignals(True)
            for r in range(row_count):
                chk = self.input_table.item(r, 0)
                full = str(chk.data(Qt.UserRole) or "") if chk is not None else ""
                if not full:
                    continue
                name_item = self.input_table.item(r, 1)
                if name_item is not None:
                    name_item.setText(self._wrap_ltr(os.path.basename(full)))
                sub_item = self.input_table.item(r, 2)
                if sub_item is not None:
                    rel_dir = _safe_rel_dir(full, folder)
                    sub_item.setText(self._wrap_ltr(rel_dir) if rel_dir else "—")
            self.input_table.blockSignals(False)
            self._update_checked_count()
            self.status_label.setText(self._tr("gui_folder_found", n=f"{row_count:,}"))
        elif folder and Path(folder).is_dir():
            self.input_empty.setText(self._tr("gui_input_no_media"))
            self.status_label.setText(self._tr("gui_folder_empty_status"))
            self._update_checked_count()
        else:
            self.input_empty.setText(self._tr("gui_input_empty"))
            self.status_label.setText(self._tr("gui_status_ready"))
            self._update_checked_count()

        if self.report is not None:
            self._refresh_report_view(preserve_selection=True)
        else:
            self.meta_label.setText(self._tr("gui_no_report_meta"))
            self._set_empty(self._tr("gui_no_report_empty"))
            self.details_title.setText(self._tr("gui_details_default"))
            self._update_gap_selection()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        # Header
        header = QFrame(objectName="header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(22, 16, 22, 16)
        hl.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = QLabel(self._tr("app_title"), objectName="title")
        self.subtitle_label = QLabel(self._tr("app_subtitle"), objectName="subtitle")
        self.subtitle_label.setWordWrap(True)
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        hl.addLayout(title_box, 1)

        lang_box = QHBoxLayout()
        lang_box.setSpacing(6)
        self.lang_label = QLabel(self._tr("gui_lang_label"), objectName="langLabel")
        self.lang_combo = QComboBox(objectName="langCombo")
        self.lang_combo.setItemDelegate(_ComboPopupDelegate(lambda: self.theme, self.lang_combo))
        for code in SUPPORTED_LANGS:
            self.lang_combo.addItem(LANG_LABELS[code], code)
        self.lang_combo.setCurrentIndex(SUPPORTED_LANGS.index(self.lang))
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        lang_box.addWidget(self.lang_label)
        lang_box.addWidget(self.lang_combo)
        self.theme_btn = QPushButton(
            self._tr("gui_theme_light" if self.theme == "dark" else "gui_theme_dark"),
            objectName="themeBtn",
        )
        self.theme_btn.setToolTip(self._tr("gui_theme_tip"))
        self.theme_btn.setCursor(Qt.PointingHandCursor)
        self.theme_btn.clicked.connect(self._toggle_theme)
        lang_box.addWidget(self.theme_btn)
        hl.addLayout(lang_box, 0)
        outer.addWidget(header)

        # Folder / options card
        card = QFrame(objectName="card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(9)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.folder_label = QLabel(self._tr("gui_folder_label"))
        row1.addWidget(self.folder_label)
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setLayoutDirection(Qt.LeftToRight)
        self.path_edit.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.path_edit.setPlaceholderText(self._tr("gui_folder_placeholder"))
        self.path_edit.setCursorPosition(0)
        row1.addWidget(self.path_edit, 1)
        self.browse_btn = QPushButton(self._tr("gui_browse"))
        self.browse_btn.clicked.connect(self.choose_folder)
        row1.addWidget(self.browse_btn)
        cl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.min_silence_label = QLabel(self._tr("gui_min_silence"))
        row2.addWidget(self.min_silence_label)
        self.spin_min = QSpinBox()
        self.spin_min.setRange(1, 1440)
        self.spin_min.setValue(int(DEFAULT_MIN_SILENCE // 60))
        self.spin_min.setSuffix(self._tr("gui_min_suffix"))
        self.spin_min.setToolTip(self._tr("gui_min_tooltip"))
        row2.addWidget(self.spin_min)
        self.min_hint_label = QLabel(self._tr("gui_min_hint"), objectName="muted")
        row2.addWidget(self.min_hint_label)
        row2.addStretch(1)
        self.stop_btn = QPushButton(self._tr("gui_stop"), objectName="danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_scan)
        row2.addWidget(self.stop_btn)
        self.start_btn = QPushButton(self._tr("gui_start"), objectName="primary")
        self.start_btn.clicked.connect(self.start_scan)
        row2.addWidget(self.start_btn)
        cl.addLayout(row2)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        cl.addWidget(self.progress)

        self.status_label = QLabel(self._tr("gui_status_ready"))
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        cl.addWidget(self.status_label)
        outer.addWidget(card)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.setTabBar(_PaddedTabBar(self.tabs))
        tab_font = QFont("Segoe UI")
        tab_font.setPixelSize(13)
        tab_font.setBold(True)
        self.tabs.tabBar().setFont(tab_font)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabBar().setElideMode(Qt.ElideNone)
        self.tabs.tabBar().setExpanding(False)
        outer.addWidget(self.tabs, 1)
        self.tab_inputs = self._build_input_files_tab()
        self.tab_results = self._build_results_tab()
        self.tab_log = self._build_log_tab()
        self.tabs.addTab(self.tab_inputs, self._tr("gui_tab_inputs"))
        self.tabs.addTab(self.tab_results, self._tr("gui_tab_results"))
        self.tabs.addTab(self.tab_log, self._tr("gui_tab_log"))

    def _build_input_files_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(9)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.select_all_btn = QPushButton(self._tr("gui_select_all"))
        self.select_all_btn.setToolTip(self._tr("gui_select_all_tip"))
        self.select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        bar.addWidget(self.select_all_btn)
        self.select_none_btn = QPushButton(self._tr("gui_select_none"))
        self.select_none_btn.setToolTip(self._tr("gui_select_none_tip"))
        self.select_none_btn.clicked.connect(lambda: self._set_all_checked(False))
        self.select_all_btn.setEnabled(False)
        self.select_none_btn.setEnabled(False)
        bar.addWidget(self.select_none_btn)
        self.follow_shortcuts_cb = QCheckBox(self._tr("gui_follow_shortcuts"))
        self.follow_shortcuts_cb.setChecked(True)
        self.follow_shortcuts_cb.setToolTip(self._tr("gui_follow_shortcuts_tip"))
        self.follow_shortcuts_cb.toggled.connect(self._on_follow_shortcuts_toggled)
        bar.addWidget(self.follow_shortcuts_cb)
        self.checked_count_label = QLabel("", objectName="muted")
        bar.addWidget(self.checked_count_label)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.input_stack = QStackedWidget()
        self.input_empty = QLabel(self._tr("gui_input_empty"), objectName="emptyState")
        self.input_empty.setAlignment(Qt.AlignCenter)
        self.input_empty.setWordWrap(True)
        self.input_stack.addWidget(self.input_empty)

        self.input_table = self._make_table([
            self._tr("gui_input_col_sel"), self._tr("gui_input_col_name"), self._tr("gui_input_col_sub"),
        ])
        ih = self.input_table.horizontalHeader()
        ih.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        ih.setSectionResizeMode(1, QHeaderView.Stretch)
        ih.setSectionResizeMode(2, QHeaderView.Stretch)
        self.input_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.input_table.itemChanged.connect(self._on_input_item_changed)
        self.input_stack.addWidget(self.input_table)
        lay.addWidget(self.input_stack, 1)
        return page

    def _stat_card(self, key: str) -> tuple[QFrame, QLabel, QLabel]:
        frame = QFrame(objectName="stat")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        key_lbl = QLabel(key, objectName="statKey")
        lay.addWidget(key_lbl)
        val = QLabel("—", objectName="statVal")
        lay.addWidget(val)
        return frame, key_lbl, val

    def _make_table(self, headers: list[str]) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setAlternatingRowColors(True)
        t.setShowGrid(False)
        t.setWordWrap(False)
        t.verticalHeader().setVisible(False)
        t.verticalHeader().setDefaultSectionSize(30)
        return t

    def _build_results_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(9)

        stats = QHBoxLayout()
        stats.setSpacing(10)
        self.stat_files, self.key_files, self.val_files = self._stat_card(self._tr("gui_stat_files"))
        self.stat_duration, self.key_duration, self.val_duration = self._stat_card(self._tr("gui_stat_duration"))
        self.stat_cut, self.key_cut, self.val_cut = self._stat_card(self._tr("gui_stat_cut"))
        self.stat_ok, self.key_ok, self.val_ok = self._stat_card(self._tr("gui_stat_ok"))
        for frame in (self.stat_files, self.stat_duration, self.stat_cut, self.stat_ok):
            stats.addWidget(frame, 1)
        lay.addLayout(stats)

        self.meta_label = QLabel("", objectName="muted")
        self.meta_label.setWordWrap(True)
        lay.addWidget(self.meta_label)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.folder_only_cb = QCheckBox(self._tr("gui_folder_only"))
        self.folder_only_cb.setChecked(True)
        self.folder_only_cb.setToolTip(self._tr("gui_folder_only_tip"))
        self.folder_only_cb.toggled.connect(self._on_filter_changed)
        filter_row.addWidget(self.folder_only_cb)
        self.show_all_cb = QCheckBox(self._tr("gui_show_all"))
        self.show_all_cb.toggled.connect(self._populate_files)
        filter_row.addWidget(self.show_all_cb)
        filter_row.addStretch(1)
        self.open_report_btn = QPushButton(self._tr("gui_open_report"))
        self.open_report_btn.setToolTip(str(REPORT_HTML))
        self.open_report_btn.clicked.connect(self.open_report)
        filter_row.addWidget(self.open_report_btn)
        self.open_dir_btn = QPushButton(self._tr("gui_open_dir"))
        self.open_dir_btn.setToolTip(str(REPORTS_DIR))
        self.open_dir_btn.clicked.connect(self.open_reports_dir)
        filter_row.addWidget(self.open_dir_btn)
        lay.addLayout(filter_row)

        self.stack = QStackedWidget()
        self.empty_label = QLabel("", objectName="emptyState")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.stack.addWidget(self.empty_label)

        splitter = QSplitter(Qt.Vertical)
        splitter.setChildrenCollapsible(False)

        self.files_table = self._make_table([
            self._tr("gui_files_col_status"), self._tr("gui_files_col_name"),
            self._tr("gui_files_col_folder"), self._tr("gui_files_col_dur"),
            self._tr("gui_files_col_cut"), self._tr("gui_files_col_count"),
        ])
        self.files_table.itemSelectionChanged.connect(self._show_selected_gaps)
        hh = self.files_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        splitter.addWidget(self.files_table)

        detail = QWidget()
        detail.setMinimumHeight(130)
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(0, 6, 0, 0)
        dl.setSpacing(6)
        self.details_title = QLabel(self._tr("gui_details_default"), objectName="sectionTitle")
        dl.addWidget(self.details_title)
        gap_bar = QHBoxLayout()
        gap_bar.setSpacing(8)
        self.remove_gaps_btn = QPushButton(self._tr("gui_remove_gaps"))
        self.remove_gaps_btn.setObjectName("danger")
        self.remove_gaps_btn.setToolTip(self._tr("gui_remove_gaps_tip"))
        self.remove_gaps_btn.setEnabled(False)
        self.remove_gaps_btn.clicked.connect(self.remove_selected_gaps)
        gap_bar.addWidget(self.remove_gaps_btn)
        self.edit_gap_btn = QPushButton(self._tr("gui_edit_gap"))
        self.edit_gap_btn.setToolTip(self._tr("gui_edit_gap_tip"))
        self.edit_gap_btn.setEnabled(False)
        self.edit_gap_btn.clicked.connect(self.edit_selected_gap)
        gap_bar.addWidget(self.edit_gap_btn)
        self.keep_old_cb = QCheckBox(self._tr("gui_keep_old"))
        self.keep_old_cb.setChecked(True)
        self.keep_old_cb.setToolTip(self._tr("gui_keep_old_tip"))
        self.keep_old_cb.toggled.connect(lambda v: self.settings.setValue("keep_old_backup", bool(v)))
        gap_bar.addWidget(self.keep_old_cb)
        self.gap_sel_label = QLabel("", objectName="muted")
        gap_bar.addWidget(self.gap_sel_label)
        gap_bar.addStretch(1)
        dl.addLayout(gap_bar)
        self.gaps_table = self._make_table([
            self._tr("gui_gaps_col_sel"), "#", self._tr("gui_gaps_col_start"),
            self._tr("gui_gaps_col_end"), self._tr("gui_gaps_col_len"),
            self._tr("gui_gaps_col_cut"), self._tr("gui_gaps_col_peak"),
            self._tr("gui_gaps_col_play"),
        ])
        gh = self.gaps_table.horizontalHeader()
        for c in (0, 1, 2, 3, 4, 6):
            gh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        gh.setSectionResizeMode(5, QHeaderView.Stretch)
        gh.setSectionResizeMode(7, QHeaderView.Fixed)
        self.gaps_table.setColumnWidth(7, 104)
        self.gaps_table.verticalHeader().setDefaultSectionSize(32)
        self.gaps_table.itemChanged.connect(self._on_gap_item_changed)
        self.gaps_table.itemSelectionChanged.connect(self._update_gap_selection)
        self.gaps_table.cellDoubleClicked.connect(self._on_gap_double_clicked)
        dl.addWidget(self.gaps_table, 1)
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([300, 200])

        self.stack.addWidget(splitter)
        lay.addWidget(self.stack, 1)
        return page

    def _build_log_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.log_desc_label = QLabel(self._tr("gui_log_desc"), objectName="muted")
        lay.addWidget(self.log_desc_label)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setLayoutDirection(Qt.LeftToRight)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFont("Consolas", 10))
        self.log.setPlaceholderText(self._tr("gui_log_placeholder"))
        lay.addWidget(self.log, 1)
        return page

    # ------------------------------------------------------------- settings
    def _restore_settings(self) -> None:
        geo = self.settings.value("geometry")
        if geo is not None:
            try:
                self.restoreGeometry(geo)
            except Exception:
                pass
        default_min = int(DEFAULT_MIN_SILENCE // 60)
        try:
            self.spin_min.setValue(int(self.settings.value("min_minutes", default_min)))
        except Exception:
            self.spin_min.setValue(default_min)
        raw_keep = self.settings.value("keep_old_backup", True)
        keep_old = raw_keep if isinstance(raw_keep, bool) else str(raw_keep).strip().lower() not in ("false", "0", "no")
        self.keep_old_cb.blockSignals(True)
        self.keep_old_cb.setChecked(keep_old)
        self.keep_old_cb.blockSignals(False)
        raw_sc = self.settings.value("follow_shortcuts", True)
        follow_sc = raw_sc if isinstance(raw_sc, bool) else str(raw_sc).strip().lower() not in ("false", "0", "no")
        self.follow_shortcuts_cb.blockSignals(True)
        self.follow_shortcuts_cb.setChecked(follow_sc)
        self.follow_shortcuts_cb.blockSignals(False)
        folder = self.settings.value("last_folder", "")
        if folder and Path(str(folder)).is_dir():
            self._set_folder(str(folder))

    def _on_follow_shortcuts_toggled(self, checked: bool) -> None:
        self.settings.setValue("follow_shortcuts", bool(checked))
        folder = self.path_edit.text().strip()
        if not self.running and folder and Path(folder).is_dir():
            self._set_folder(folder)

    def _save_settings(self) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("min_minutes", self.spin_min.value())
        self.settings.setValue("last_folder", self.path_edit.text().strip())
        self.settings.setValue("keep_old_backup", self.keep_old_cb.isChecked())
        self.settings.setValue("follow_shortcuts", self.follow_shortcuts_cb.isChecked())

    def _set_folder(self, folder: str, *, sync: bool = False) -> None:
        folder = os.path.normpath(folder)
        self.path_edit.setText(folder)
        self.path_edit.setCursorPosition(0)
        self.path_edit.setToolTip(folder)
        self._discover_token += 1
        token = self._discover_token
        if self.report is not None:
            self._update_summary()
            self._populate_files()
        follow_sc = self.follow_shortcuts_cb.isChecked()
        if sync:
            files = (
                [str(p) for p in discover([folder], follow_shortcuts=follow_sc)]
                if folder and Path(folder).is_dir() else []
            )
            self._on_discover_done(token, folder, files)
            return
        self.status_label.setText(self._tr("status_scanning_search"))
        th = _DiscoverThread(token, folder, follow_shortcuts=follow_sc, parent=self)
        self._discover_threads.append(th)
        th.done.connect(self._on_discover_done)
        th.finished.connect(lambda t=th: self._discover_threads.remove(t) if t in self._discover_threads else None)
        th.finished.connect(th.deleteLater)
        th.start()

    def _on_discover_done(self, token: int, folder: str, files: list) -> None:
        if token != self._discover_token:
            return
        self._apply_folder_files(folder, files)
        if files:
            self.status_label.setText(self._tr("gui_folder_found", n=f"{len(files):,}"))
        else:
            self.status_label.setText(self._tr("gui_folder_empty_status"))

    def _apply_folder_files(self, folder: str, files: list[str]) -> list[str]:
        self.input_table.blockSignals(True)
        self.input_table.setRowCount(0)
        if not files:
            self.input_empty.setText(self._tr("gui_input_no_media"))
            self.input_stack.setCurrentIndex(0)
            self.input_table.blockSignals(False)
            self._update_checked_count()
            return files

        self.input_table.setRowCount(len(files))
        for r, full in enumerate(files):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            chk.setCheckState(Qt.Checked)
            chk.setData(Qt.UserRole, full)
            chk.setToolTip(full)
            self.input_table.setItem(r, 0, chk)

            name_item = QTableWidgetItem(self._wrap_ltr(os.path.basename(full)))
            name_item.setToolTip(full)
            fnt = name_item.font()
            fnt.setBold(True)
            name_item.setFont(fnt)
            self.input_table.setItem(r, 1, name_item)

            rel_dir = _safe_rel_dir(full, folder)
            sub_item = QTableWidgetItem(self._wrap_ltr(rel_dir) if rel_dir else "—")
            sub_item.setToolTip(full)
            sub_item.setForeground(self._color("muted"))
            self.input_table.setItem(r, 2, sub_item)
        self.input_table.blockSignals(False)
        self.input_stack.setCurrentIndex(1)
        self._update_checked_count()
        return files

    def _checked_files(self) -> list[str]:
        out = []
        for r in range(self.input_table.rowCount()):
            it = self.input_table.item(r, 0)
            if it is not None and it.checkState() == Qt.Checked:
                p = it.data(Qt.UserRole)
                if p:
                    out.append(str(p))
        return out

    def _set_all_checked(self, checked: bool) -> None:
        if self.running or self.input_table.rowCount() == 0:
            return
        self.input_table.blockSignals(True)
        state = Qt.Checked if checked else Qt.Unchecked
        for r in range(self.input_table.rowCount()):
            it = self.input_table.item(r, 0)
            if it is not None:
                it.setCheckState(state)
        self.input_table.blockSignals(False)
        self._update_checked_count()

    def _on_input_item_changed(self, item) -> None:
        if item is not None and item.column() == 0:
            self._update_checked_count()

    def _update_checked_count(self) -> None:
        total = self.input_table.rowCount()
        checked = len(self._checked_files()) if total else 0
        if total:
            self.checked_count_label.setText(
                self._tr("gui_checked_count", checked=f"{checked:,}", total=f"{total:,}"))
        else:
            self.checked_count_label.setText("")
        can_edit = total > 0 and not self.running
        self.select_all_btn.setEnabled(can_edit)
        self.select_none_btn.setEnabled(can_edit)
        self.input_table.setEnabled(not self.running)

    def choose_folder(self) -> None:
        start = self.path_edit.text().strip()
        if not start or not Path(start).is_dir():
            start = ""
            for cand in (str(Path.home() / "Videos"), str(Path.home())):
                if Path(cand).is_dir():
                    start = cand
                    break
        folder = QFileDialog.getExistingDirectory(
            self, self._tr("gui_dialog_folder"), start, QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks)
        if folder:
            self._set_folder(folder)
            self._save_settings()
            self.tabs.setCurrentWidget(self.tab_inputs)

    # ------------------------------------------------------------- report
    def _refresh_report_view(self, *, preserve_selection: bool = False,
                               skip_gaps_for: set[str] | None = None) -> None:
        """Refresh summary and tables, optionally preserving the selected file and ticked gaps."""
        sel_file = str((self._current_gap_file() or {}).get("path", "")) if preserve_selection else ""
        sel_gaps = set(self._selected_gap_rows()) if preserve_selection else set()
        self._update_summary()
        self._populate_files()
        if preserve_selection and sel_file and self._select_file_by_path(sel_file):
            skip = skip_gaps_for or set()
            if sel_gaps and self._file_key(sel_file) not in skip:
                self.gaps_table.blockSignals(True)
                for r in range(self.gaps_table.rowCount()):
                    it = self.gaps_table.item(r, 0)
                    if (it is not None and (it.flags() & Qt.ItemIsUserCheckable)
                            and int(it.data(Qt.UserRole) or (r + 1)) in sel_gaps):
                        it.setCheckState(Qt.Checked)
                self.gaps_table.blockSignals(False)
                self._update_gap_selection()

    def _current_report_sig(self) -> tuple[int, int] | None:
        try:
            st = os.stat(REPORT_JSON)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _poll_report_changes(self) -> None:
        sig = self._current_report_sig()
        if sig == self._report_sig:
            return
        if self._report_proc is not None:
            return
        skip = set(self._cut_jobs) | {j["key"] for j in self._cut_queue} | self._just_cut_keys
        self.load_report(preserve_selection=True, skip_gaps_for=(skip or None))
        if not self.running and not self._cut_busy() and sig is not None:
            self.status_label.setText(self._tr("status_report_reloaded"))

    def load_report(self, sync_spin: bool = False, preserve_selection: bool = False,
                    skip_gaps_for: set[str] | None = None) -> None:
        self._report_sig = self._current_report_sig()
        data = read_json(REPORT_JSON) if REPORT_JSON.is_file() else None
        self.report = data if isinstance(data, dict) else None
        if self.report is None:
            for val in (self.val_files, self.val_duration, self.val_cut, self.val_ok):
                val.setText("—")
            self.meta_label.setText(self._tr("gui_no_report_meta"))
            self.files_table.setRowCount(0)
            self.gaps_table.setRowCount(0)
            self._update_gap_selection()
            self._set_empty(self._tr("gui_no_report_empty"))
            self._refresh_report_buttons()
            return

        params = self.report.get("params") or {}
        if sync_spin:
            try:
                mins = float(params.get("min_silence", DEFAULT_MIN_SILENCE)) / 60.0
                if abs(mins - round(mins)) < 1e-6 and 1 <= round(mins) <= 1440:
                    self.spin_min.setValue(int(round(mins)))
            except Exception:
                pass
        self._refresh_report_view(preserve_selection=preserve_selection, skip_gaps_for=skip_gaps_for)
        self._refresh_report_buttons()

    def _refresh_report_buttons(self) -> None:
        self.open_report_btn.setEnabled(REPORT_HTML.is_file())
        self.open_dir_btn.setEnabled(REPORTS_DIR.is_dir())

    def _folder_filter_active(self) -> bool:
        return bool(self.folder_only_cb.isChecked() and self.path_edit.text().strip())

    def _scoped_files(self) -> list:
        files = list((self.report or {}).get("files") or [])
        if self._folder_filter_active():
            folder = self.path_edit.text().strip()
            files = [f for f in files if _is_under(str(f.get("path", "")), folder)]
        return files

    def _on_filter_changed(self, *_args) -> None:
        self._update_summary()
        self._populate_files()

    def _update_summary(self) -> None:
        if self.report is None:
            return
        summary = self.report.get("summary") or {}
        params = self.report.get("params") or {}
        errors = self.report.get("errors") or {}
        if self._folder_filter_active():
            folder = self.path_edit.text().strip()
            files = self._scoped_files()
            total_files = len(files)
            total_duration = sum(float(f.get("duration", 0.0) or 0.0) for f in files)
            total_cut = sum(float(f.get("cut_seconds", 0.0) or 0.0) for f in files)
            files_ok = sum(1 for f in files if f.get("status") == "ok")
            error_count = sum(1 for p in errors if _is_under(str(p), folder))
        else:
            total_files = int(summary.get("total_files", 0) or 0)
            total_duration = float(summary.get("total_duration", 0.0) or 0.0)
            total_cut = float(summary.get("total_cut", 0.0) or 0.0)
            files_ok = int(summary.get("files_ok", 0) or 0)
            error_count = int(summary.get("errors", 0) or 0)
        self.val_files.setText(f"{total_files:,}")
        self.val_duration.setText(fmt_duration_short(total_duration, self.lang))
        self.val_cut.setText(fmt_duration_short(total_cut, self.lang))
        self.val_ok.setText(f"{files_ok:,}")
        generated_at = self.report.get("generated_at", "—")
        meta = self._tr(
            "gui_meta_line",
            generated_at=generated_at,
            min_label=fmt_gap_label(float(params.get("min_silence", DEFAULT_MIN_SILENCE) or DEFAULT_MIN_SILENCE), self.lang),
        )
        if self._folder_filter_active():
            meta += self._tr("gui_meta_folder")
        if error_count:
            meta += self._tr("gui_meta_errors", n=error_count)
        else:
            meta += self._tr("gui_meta_no_errors")
        self.meta_label.setText(meta)

    def _set_empty(self, text: str) -> None:
        self.empty_label.setText(text)
        self.stack.setCurrentIndex(0)

    def _populate_files(self, *_args) -> None:
        if self.report is None:
            return
        files = self._scoped_files()
        files.sort(key=lambda f: (natural_key(str(f.get("root", ""))), natural_key(str(f.get("relpath", "")))))
        show_all = self.show_all_cb.isChecked()
        rows = files if show_all else [f for f in files if f.get("status") == "ok"]
        params = self.report.get("params") or {}
        min_label = fmt_gap_label(float(params.get("min_silence", DEFAULT_MIN_SILENCE) or DEFAULT_MIN_SILENCE), self.lang)

        self.files_table.blockSignals(True)
        self.files_table.setRowCount(0)
        self.gaps_table.setRowCount(0)
        self.files_table.setRowCount(len(rows))

        for r, f in enumerate(rows):
            status = str(f.get("status", ""))
            status_item = QTableWidgetItem(self._status_text(status))
            status_item.setTextAlignment(Qt.AlignCenter)
            if status == "ok":
                status_item.setForeground(self._color("status_ok"))
            elif status == "no_speech":
                status_item.setForeground(self._color("status_warn"))
            else:
                status_item.setForeground(self._color("status_mute"))
            font = status_item.font()
            font.setBold(status == "ok")
            status_item.setFont(font)
            status_item.setData(Qt.UserRole, f)
            self.files_table.setItem(r, 0, status_item)

            full_path = str(f.get("path", ""))
            name = os.path.basename(full_path) or str(f.get("relpath") or full_path)
            name_item = QTableWidgetItem(self._wrap_ltr(name))
            name_item.setToolTip(full_path)
            fnt = name_item.font()
            fnt.setBold(True)
            name_item.setFont(fnt)
            self.files_table.setItem(r, 1, name_item)

            folder_item = QTableWidgetItem(self._wrap_ltr(str(f.get("root", ""))))
            folder_item.setToolTip(full_path)
            folder_item.setForeground(self._color("muted"))
            self.files_table.setItem(r, 2, folder_item)

            dur_item = QTableWidgetItem(fmt_hms(float(f.get("duration", 0.0))))
            dur_item.setTextAlignment(Qt.AlignCenter)
            self.files_table.setItem(r, 3, dur_item)

            cut_s = float(f.get("cut_seconds", 0.0) or 0.0)
            cut_item = QTableWidgetItem(fmt_hms(cut_s) if cut_s > 0 else "—")
            cut_item.setTextAlignment(Qt.AlignCenter)
            if cut_s > 0:
                cut_item.setForeground(self._color("cut_fg"))
            self.files_table.setItem(r, 4, cut_item)

            n_notes = len(f.get("notes") or [])
            cnt_item = QTableWidgetItem(str(n_notes))
            cnt_item.setTextAlignment(Qt.AlignCenter)
            self.files_table.setItem(r, 5, cnt_item)

        self.files_table.blockSignals(False)

        if not rows:
            self._update_gap_selection()
            if not files:
                if self._folder_filter_active():
                    self._set_empty(self._tr("gui_empty_no_folder_files"))
                else:
                    self._set_empty(self._tr("gui_empty_no_report"))
            elif not show_all:
                key = "gui_empty_no_silence_scope_folder" if self._folder_filter_active() else "gui_empty_no_silence_scope_all"
                self._set_empty(self._tr(key, min_label=min_label))
            else:
                self._set_empty(self._tr("gui_empty_none"))
            return

        self.stack.setCurrentIndex(1)
        self.files_table.setCurrentCell(0, 0)
        self._show_selected_gaps()

    def _show_selected_gaps(self) -> None:
        row = self.files_table.currentRow()
        if row < 0 or self.report is None:
            self.details_title.setText(self._tr("gui_details_default"))
            self.gaps_table.setRowCount(0)
            self._update_gap_selection()
            return
        item = self.files_table.item(row, 0)
        f = item.data(Qt.UserRole) if item is not None else None
        if not isinstance(f, dict):
            self.gaps_table.setRowCount(0)
            self._update_gap_selection()
            return
        notes = list(f.get("notes") or [])
        status = f.get("status")
        if not notes:
            if status == "no_speech":
                self.details_title.setText(self._tr("gui_details_no_speech"))
            else:
                self.details_title.setText(self._tr("gui_details_no_gaps"))
            self.gaps_table.setRowCount(0)
            self._update_gap_selection()
            return

        full_path = str(f.get("path", ""))
        fkey = self._file_key(full_path)
        file_overrides = self._gap_overrides.get(fkey) or {}
        name = os.path.basename(full_path)
        self.details_title.setText(self._tr("gui_details_file", name=name))
        self.gaps_table.blockSignals(True)
        self.gaps_table.setRowCount(len(notes))
        for j, n in enumerate(notes, 1):
            table_row = j - 1
            start_s = float(n.get("start", 0.0))
            det_cut_s = float(n.get("cut_start", start_s))
            det_cut_e = float(n.get("cut_end", float(n.get("end", 0.0))))
            ov = file_overrides.get(j)
            if ov is not None:
                eff_s, eff_e = ov
                eff_len = max(0.0, eff_e - eff_s)
                can_cut = eff_len >= 0.2
                play_s = eff_s
            else:
                eff_s, eff_e = det_cut_s, det_cut_e
                eff_len = float(n.get("cut_length", n.get("length", 0.0)) or 0.0)
                can_cut = bool(n.get("cut"))
                play_s = start_s
            chk = QTableWidgetItem()
            if can_cut:
                chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk.setCheckState(Qt.Unchecked)
                if ov is not None:
                    orig_txt = f"{fmt_clock_exact(det_cut_s)} – {fmt_clock_exact(det_cut_e)}"
                    chk.setToolTip(self._tr("gui_gap_tip_edited", dur=fmt_hms(eff_len), orig=orig_txt))
                else:
                    chk.setToolTip(self._tr("gui_gap_tip_cut", dur=fmt_hms(eff_len)))
            else:
                chk.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk.setToolTip(
                    self._tr("gui_gap_tip_blocked")
                    + (self._tr("gui_gap_tip_protected") if n.get("protected") else "")
                )
            chk.setData(Qt.UserRole, j)
            chk.setData(Qt.UserRole + 1, eff_len)
            chk.setData(Qt.UserRole + 2, (eff_s, eff_e) if can_cut else None)
            self.gaps_table.setItem(table_row, 0, chk)

            vals = [
                str(j),
                fmt_clock(start_s),
                fmt_clock(float(n.get("end", 0.0))),
                fmt_hms(float(n.get("length", 0.0))),
                "",
                peak_label(n.get("peak_db"), self.lang, n.get("mean_db")),
            ]
            if ov is not None:
                range_txt = f"{fmt_clock(eff_s)} – {fmt_clock(eff_e)}"
                if is_rtl(self.lang):
                    range_txt = f"\u200e{range_txt}\u200e"
                vals[4] = f"{range_txt} {self._tr('gui_gap_edited_tag')}"
            elif n.get("cut"):
                cut_start = fmt_clock(det_cut_s)
                cut_end = fmt_clock(det_cut_e)
                range_txt = f"{cut_start} – {cut_end}"
                vals[4] = f"\u200e{range_txt}\u200e" if is_rtl(self.lang) else range_txt
            elif n.get("protected"):
                vals[4] = self._tr("protected_loud")
            else:
                vals[4] = "—"
            for c, text in enumerate(vals, start=1):
                it = QTableWidgetItem(text)
                it.setTextAlignment(Qt.AlignCenter)
                if c == 5 and ov is not None:
                    it.setForeground(self._color("cut_fg"))
                    fnt = it.font()
                    fnt.setBold(True)
                    it.setFont(fnt)
                    orig_txt = f"{fmt_clock_exact(det_cut_s)} – {fmt_clock_exact(det_cut_e)}"
                    it.setToolTip(self._tr("gui_gap_tip_edited", dur=fmt_hms(eff_len), orig=orig_txt))
                elif c == 6:
                    cls, _ = peak_level_info(n.get("peak_db"), self.lang, n.get("mean_db"))
                    if cls == "loud":
                        it.setForeground(self._color("peak_loud"))
                    elif cls == "quiet":
                        it.setForeground(self._color("peak_quiet"))
                self.gaps_table.setItem(table_row, c, it)

            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(4, 2, 4, 2)
            hl.setSpacing(0)
            btn = QPushButton(self._tr("gui_play_btn"))
            btn.setObjectName("playBtn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(self._tr("gui_play_tip", time=fmt_clock(play_s)))
            btn.clicked.connect(
                lambda _checked=False, p=full_path, s=play_s: self.play_gap(p, s))
            hl.addWidget(btn, 0, Qt.AlignCenter)
            self.gaps_table.setCellWidget(table_row, 7, holder)
        self.gaps_table.blockSignals(False)
        self._update_gap_selection()

    def _selected_gap_rows(self) -> list[int]:
        """1-based gap numbers whose checkbox is ticked."""
        out: list[int] = []
        for r in range(self.gaps_table.rowCount()):
            it = self.gaps_table.item(r, 0)
            if it is not None and (it.flags() & Qt.ItemIsUserCheckable) and it.checkState() == Qt.Checked:
                num = it.data(Qt.UserRole)
                out.append(int(num) if num is not None else r + 1)
        return out

    def _selected_gap_cut_seconds(self) -> float:
        cuts: list[list[float]] = []
        for r in range(self.gaps_table.rowCount()):
            it = self.gaps_table.item(r, 0)
            if it is not None and (it.flags() & Qt.ItemIsUserCheckable) and it.checkState() == Qt.Checked:
                rng = it.data(Qt.UserRole + 2)
                if isinstance(rng, tuple) and len(rng) == 2:
                    cuts.append([float(rng[0]), float(rng[1])])
        return sum(b - a for a, b in _merge_cuts(cuts))

    def _on_gap_double_clicked(self, row: int, col: int) -> None:
        if col == 0 or row < 0:
            return
        self.gaps_table.setCurrentCell(row, col)
        self.edit_selected_gap()

    def edit_selected_gap(self) -> None:
        """Open a dialog to manually shorten/lengthen the selected gap's cut range."""
        row = self.gaps_table.currentRow()
        if row < 0 or self.proc_mode == "scan" or self.cancelling:
            return
        f = self._current_gap_file()
        if f is None:
            return
        path = str(f.get("path", ""))
        if not path or self._cut_job_state(path)[0]:
            return
        notes = list(f.get("notes") or [])
        if row >= len(notes):
            return
        n = notes[row]
        gap_idx = row + 1
        duration = float(f.get("duration", 0.0) or 0.0)
        det_s = float(n.get("cut_start", n.get("start", 0.0)) or 0.0)
        det_e = float(n.get("cut_end", n.get("end", duration)) or duration)
        fkey = self._file_key(path)
        cur_s, cur_e = (self._gap_overrides.get(fkey) or {}).get(gap_idx, (det_s, det_e))

        dlg = _GapRangeDialog(
            self,
            name=os.path.basename(path),
            gap_index=gap_idx,
            duration=duration,
            det_start=det_s,
            det_end=det_e,
            cur_start=cur_s,
            cur_end=cur_e,
            tr=self._tr,
            lang=self.lang,
            theme=self.theme,
        )
        if dlg.exec_() != QDialog.Accepted:
            return
        prev_checked = set(self._selected_gap_rows())
        if dlg.reset_requested:
            ov_map = self._gap_overrides.get(fkey)
            if ov_map is not None:
                ov_map.pop(gap_idx, None)
                if not ov_map:
                    self._gap_overrides.pop(fkey, None)
            if not n.get("cut"):
                prev_checked.discard(gap_idx)
        elif dlg.result_range is not None:
            self._gap_overrides.setdefault(fkey, {})[gap_idx] = dlg.result_range
            prev_checked.add(gap_idx)
        else:
            return
        self._show_selected_gaps()
        if 0 <= row < self.gaps_table.rowCount():
            self.gaps_table.setCurrentCell(row, 5)
        self.gaps_table.blockSignals(True)
        for r in range(self.gaps_table.rowCount()):
            it = self.gaps_table.item(r, 0)
            if (it is not None and (it.flags() & Qt.ItemIsUserCheckable)
                    and int(it.data(Qt.UserRole) or (r + 1)) in prev_checked):
                it.setCheckState(Qt.Checked)
        self.gaps_table.blockSignals(False)
        self._update_gap_selection()

    def _on_gap_item_changed(self, item) -> None:
        if item is not None and item.column() == 0:
            self._update_gap_selection()

    def _file_key(self, path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    def _max_cut_workers(self) -> int:
        return max(1, min(MAX_CONCURRENT_CUTS, physical_core_count()))

    def _cut_busy(self) -> bool:
        return bool(self._cut_jobs or self._cut_queue or self._report_proc is not None)

    def _cut_job_state(self, path: str) -> tuple[str, int]:
        if not path:
            return "", 0
        key = self._file_key(path)
        if key in self._cut_jobs or key in self._just_cut_keys:
            return "running", 0
        for pos, job in enumerate(self._cut_queue, 1):
            if job["key"] == key:
                return "queued", pos
        return "", 0

    def _update_gap_selection(self) -> None:
        cur = self._current_gap_file()
        state, pos = self._cut_job_state(str((cur or {}).get("path", "")))
        picks = self._selected_gap_rows()
        if state == "running":
            self.gap_sel_label.setText(self._tr("gui_gap_job_running"))
        elif state == "queued":
            self.gap_sel_label.setText(self._tr("gui_gap_job_queued", pos=pos))
        elif picks:
            self.gap_sel_label.setText(self._tr(
                "gui_gap_sel_count", n=len(picks), dur=fmt_hms(self._selected_gap_cut_seconds())))
        elif self.gaps_table.rowCount() > 0:
            self.gap_sel_label.setText(self._tr("gui_gap_sel_hint"))
        else:
            self.gap_sel_label.setText("")
        can_queue = (self.proc_mode != "scan") and not self.cancelling and (state == "")
        self.remove_gaps_btn.setEnabled(bool(picks) and can_queue)
        self.edit_gap_btn.setEnabled((self.gaps_table.currentRow() >= 0) and can_queue)

    def _current_gap_file(self) -> dict | None:
        row = self.files_table.currentRow()
        if row < 0:
            return None
        item = self.files_table.item(row, 0)
        f = item.data(Qt.UserRole) if item is not None else None
        return f if isinstance(f, dict) else None

    def _select_file_by_path(self, path: str) -> bool:
        want = os.path.normcase(os.path.abspath(path))
        for r in range(self.files_table.rowCount()):
            it = self.files_table.item(r, 0)
            f = it.data(Qt.UserRole) if it is not None else None
            if isinstance(f, dict) and os.path.normcase(os.path.abspath(str(f.get("path", "")))) == want:
                self.files_table.setCurrentCell(r, 0)
                self._show_selected_gaps()
                return True
        return False

    def remove_selected_gaps(self) -> None:
        """Queue selected gaps from one file via `silence_tool.py cut-gaps` (up to 2 concurrent, max 1 video)."""
        if self.proc_mode == "scan" or self.cancelling:
            return
        picks = self._selected_gap_rows()
        if not picks:
            QMessageBox.warning(
                self, self._tr("dlg_no_gap_title"), self._tr("dlg_no_gap_body"))
            return
        f = self._current_gap_file()
        if f is None:
            return
        path = str(f.get("path", ""))
        if self._cut_job_state(path)[0]:
            return
        if not path or not Path(path).is_file():
            QMessageBox.warning(
                self, self._tr("dlg_file_missing_title"),
                self._tr("dlg_file_missing_cut", path=path))
            return
        notes = list(f.get("notes") or [])
        fkey = self._file_key(path)
        file_overrides = self._gap_overrides.get(fkey) or {}
        if any(i < 1 or i > len(notes) or (not notes[i - 1].get("cut") and i not in file_overrides) for i in picks):
            QMessageBox.warning(
                self, self._tr("dlg_invalid_gap_title"), self._tr("dlg_invalid_gap_body"))
            return
        eff_cuts = _merge_cuts([
            list(file_overrides[i]) if i in file_overrides else [
                float(notes[i - 1].get("cut_start", 0.0)),
                float(notes[i - 1].get("cut_end", 0.0)),
            ]
            for i in picks
        ])
        total_cut = sum(b - a for a, b in eff_cuts)
        name = os.path.basename(path)
        stem = Path(path).stem
        old_preview = unique_old_path(path).name
        delete_old = not self.keep_old_cb.isChecked()
        body_key = "dlg_confirm_cut_body_delete_old" if delete_old else "dlg_confirm_cut_body"
        text = self._tr(
            body_key,
            n=len(picks), dur=fmt_hms(total_cut), name=name,
            old_name=old_preview, stem=stem,
        )
        ans = QMessageBox.question(
            self, self._tr("dlg_confirm_cut_title"), text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        if self.proc_mode == "scan" or self.cancelling or self._cut_job_state(path)[0]:
            return

        params = (self.report or {}).get("params") or {}
        try:
            min_s = float(params.get("min_silence", DEFAULT_MIN_SILENCE))
            pad = float(params.get("pad", 0.4))
        except (TypeError, ValueError):
            min_s, pad = DEFAULT_MIN_SILENCE, 0.4
        max_peak_val: float | None = None
        max_peak = params.get("max_gap_peak_db")
        if max_peak is not None:
            try:
                max_peak_val = float(max_peak)
            except (TypeError, ValueError):
                max_peak_val = None
        cmd_args = [
            "-u", str(SCRIPT), "cut-gaps", path,
            "--gaps", ",".join(str(i) for i in picks),
            "--min-silence", f"{min_s:g}",
            "--pad", f"{pad:g}",
            "--lang", self.lang,
            "--no-report",
        ]
        ranges_parts = [
            f"{i}={file_overrides[i][0]:.3f}-{file_overrides[i][1]:.3f}"
            for i in picks if i in file_overrides
        ]
        if ranges_parts:
            cmd_args += ["--ranges", ",".join(ranges_parts)]
        if max_peak_val is not None:
            cmd_args += ["--max-gap-peak-db", f"{max_peak_val:g}"]
        if delete_old:
            cmd_args.append("--delete-old")

        self._cleanup_paths_file()
        if not self._cut_busy():
            self._cut_batch_total = 0
            self._cut_batch_ok = 0
            self._cut_batch_failed = 0
            self._cut_last_ok_target = ""
            self._cut_last_delete_old = False
            self._cut_last_exit_code = 0
            self._just_cut_keys.clear()
            self._report_dirty = False
            self.cancelling = False
            self.log.clear()

        self._report_params = (min_s, pad, max_peak_val, self.lang)
        job = {
            "key": self._file_key(path),
            "path": path,
            "name": name,
            "has_video": bool(f.get("has_video")),
            "delete_old": delete_old,
            "picks": list(picks),
            "cmd_args": cmd_args,
            "buf": "",
            "proc": None,
        }
        self._cut_queue.append(job)
        self._cut_batch_total += 1
        self.proc_mode = "cut"
        self._set_running(True)
        self._append_log(f"[queue] {name} (--gaps {','.join(str(i) for i in picks)})")
        self._pump_cut_queue()

    def _make_qprocess(self) -> QProcess:
        proc = QProcess(self)
        proc.setWorkingDirectory(str(APP_DIR))
        proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        proc.setProcessEnvironment(env)
        return proc

    def _kill_qprocess_tree(self, proc: QProcess | None) -> None:
        if proc is None:
            return
        pid = int(proc.processId())
        if pid > 0:
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.Popen(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
                return
            except Exception:
                pass
        try:
            proc.kill()
        except Exception:
            pass

    def _pump_cut_queue(self) -> None:
        if self.cancelling or self.proc_mode == "scan":
            return
        max_w = self._max_cut_workers()
        active_videos = sum(1 for j in self._cut_jobs.values() if j["has_video"])
        idx = 0
        while idx < len(self._cut_queue) and len(self._cut_jobs) < max_w:
            cand = self._cut_queue[idx]
            # Keep at most one video cut-gaps job running to avoid NVMe contention and peak temp doubling.
            if cand["has_video"] and active_videos >= MAX_CONCURRENT_VIDEO_CUTS:
                idx += 1
                continue
            self._cut_queue.pop(idx)
            if cand["has_video"]:
                active_videos += 1
            self._launch_cut_job(cand)
        self._update_cut_status()
        self._update_gap_selection()

    def _launch_cut_job(self, job: dict) -> None:
        proc = self._make_qprocess()
        proc.readyReadStandardOutput.connect(lambda j=job: self._on_cut_job_output(j))
        proc.finished.connect(lambda code, status, j=job: self._on_cut_job_finished(j, code, status))
        proc.errorOccurred.connect(lambda err, j=job: self._on_cut_job_error(j, err))
        job["proc"] = proc
        self._cut_jobs[job["key"]] = job
        del_flag = " --delete-old" if job.get("delete_old") else ""
        self._append_log(
            f"$ [{job['name']}] python silence_tool.py cut-gaps \"{job['name']}\" "
            f"--gaps {','.join(str(i) for i in job['picks'])} --no-report{del_flag}")
        proc.start(sys.executable, job["cmd_args"])

    def _update_cut_status(self) -> None:
        if self.cancelling or self.proc_mode != "cut":
            return
        active = len(self._cut_jobs)
        queued = len(self._cut_queue)
        done = self._cut_batch_ok + self._cut_batch_failed
        total = self._cut_batch_total
        if total == 1 and active == 1 and queued == 0:
            job = next(iter(self._cut_jobs.values()))
            self.progress.setRange(0, 0)
            st_key = "status_cutting_delete_old" if job.get("delete_old") else "status_cutting"
            self.status_label.setText(self._tr(st_key, n=len(job["picks"]), name=job["name"]))
            return
        if active or queued or self._report_proc is not None:
            if done > 0 and total > 0:
                self.progress.setRange(0, total)
                self.progress.setValue(done)
            else:
                self.progress.setRange(0, 0)
            self.status_label.setText(self._tr(
                "status_cut_progress", active=active, queued=queued, done=done, total=total))

    def _on_cut_job_output(self, job: dict) -> None:
        proc = job.get("proc")
        if proc is None:
            return
        raw = bytes(proc.readAllStandardOutput())
        if not raw:
            return
        job["buf"] += raw.decode("utf-8", "replace")
        while "\n" in job["buf"]:
            line, job["buf"] = job["buf"].split("\n", 1)
            text = line.rstrip("\r")
            self._append_log(f"[{job['name']}] {text}")
            if self._cut_batch_total == 1 and not self.cancelling:
                if text.startswith("Re-analyzing updated file"):
                    self.status_label.setText(self._tr("status_cut_reanalyze"))
                elif text.startswith("Updated analysis saved"):
                    self.status_label.setText(self._tr("status_cut_saved"))

    def _on_cut_job_error(self, job: dict, err) -> None:
        if err != QProcess.FailedToStart or job["key"] not in self._cut_jobs:
            return
        proc = job.get("proc")
        self._cut_jobs.pop(job["key"], None)
        job["proc"] = None
        if proc is not None:
            proc.deleteLater()
        self._cut_batch_failed += 1
        self._append_log(f"[{job['name']}] {self._tr('status_start_failed')}")
        self._pump_cut_queue()
        self._maybe_finish_cut_batch()

    def _resolve_cut_target_path(self, src: str) -> str:
        if src and Path(src).is_file():
            return src
        if src and self.report:
            src_p = Path(src)
            for f in (self.report or {}).get("files") or []:
                p = Path(str(f.get("path", "")))
                if (os.path.normcase(str(p.parent)) == os.path.normcase(str(src_p.parent))
                        and p.stem == src_p.stem and p.is_file()):
                    return str(p)
        return ""

    def _on_cut_job_finished(self, job: dict, exit_code: int, exit_status) -> None:
        if job["key"] not in self._cut_jobs:
            return
        self._on_cut_job_output(job)
        if job["buf"].strip():
            self._append_log(f"[{job['name']}] {job['buf'].rstrip(chr(13))}")
            job["buf"] = ""
        proc = job.get("proc")
        self._cut_jobs.pop(job["key"], None)
        job["proc"] = None
        if proc is not None:
            proc.deleteLater()

        if not self.cancelling:
            if exit_status == QProcess.NormalExit and exit_code == 0:
                self._cut_batch_ok += 1
                self._cut_last_ok_target = job["path"]
                self._cut_last_delete_old = bool(job.get("delete_old"))
                self._just_cut_keys.add(job["key"])
                self._gap_overrides.pop(job["key"], None)
                self._request_report_rebuild()
            else:
                self._cut_batch_failed += 1
                self._cut_last_exit_code = exit_code
        self._pump_cut_queue()
        self._maybe_finish_cut_batch()

    def _request_report_rebuild(self) -> None:
        if self.cancelling or self._report_params is None:
            return
        if self._report_proc is not None:
            self._report_dirty = True
            return
        min_s, pad, max_peak, lang = self._report_params
        cmd_args = [
            "-u", str(SCRIPT), "report",
            "--min-silence", f"{min_s:g}",
            "--pad", f"{pad:g}",
            "--lang", lang,
        ]
        if max_peak is not None:
            cmd_args += ["--max-gap-peak-db", f"{max_peak:g}"]
        proc = self._make_qprocess()
        proc.finished.connect(self._on_report_finished)
        proc.errorOccurred.connect(self._on_report_error)
        self._report_proc = proc
        proc.start(sys.executable, cmd_args)

    def _on_report_error(self, err) -> None:
        if err != QProcess.FailedToStart or self._report_proc is None:
            return
        proc = self._report_proc
        self._report_proc = None
        proc.deleteLater()
        self._report_dirty = False
        self._maybe_finish_cut_batch()

    def _on_report_finished(self, exit_code: int, exit_status) -> None:
        if self._report_proc is None:
            return
        proc = self._report_proc
        self._report_proc = None
        proc.deleteLater()
        if not self.cancelling and exit_status == QProcess.NormalExit and exit_code == 0:
            skip_keys = set(self._just_cut_keys)
            self._just_cut_keys.clear()
            self.load_report(preserve_selection=True, skip_gaps_for=skip_keys)
        if self._report_dirty and not self.cancelling:
            self._report_dirty = False
            self._request_report_rebuild()
            return
        self._update_cut_status()
        self._maybe_finish_cut_batch()

    def _maybe_finish_cut_batch(self) -> None:
        if self._cut_jobs or self._cut_queue or self._report_proc is not None:
            return
        if self.proc_mode != "cut":
            return
        total = self._cut_batch_total
        ok = self._cut_batch_ok
        failed = self._cut_batch_failed
        cancelled = self.cancelling
        last_src = self._cut_last_ok_target
        last_code = self._cut_last_exit_code
        self._cut_batch_total = 0
        self._cut_batch_ok = 0
        self._cut_batch_failed = 0
        self._cut_last_ok_target = ""
        self._just_cut_keys.clear()
        self._report_dirty = False
        self.cancelling = False
        self.proc_mode = None
        self._set_running(False)
        self.stop_btn.setEnabled(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(1 if (ok > 0 and not cancelled) else 0)

        if cancelled:
            self.load_report(preserve_selection=True)
            self.status_label.setText(self._tr(
                "status_cut_batch_cancelled" if total > 1 else "status_cut_cancelled"))
        elif total == 1 and ok == 1:
            target = self._resolve_cut_target_path(last_src)
            selected = False
            if target:
                selected = self._select_file_by_path(target)
                if not selected and not self.show_all_cb.isChecked():
                    self.show_all_cb.setChecked(True)
                    selected = self._select_file_by_path(target)
            done_key = "status_cut_done_delete_old" if self._cut_last_delete_old else "status_cut_done"
            msg = self._tr(done_key, name=os.path.basename(target or last_src))
            if target and not selected:
                msg += self._tr("status_cut_done_missing")
            self.status_label.setText(msg)
        elif total == 1:
            self.status_label.setText(self._tr("status_cut_failed", code=last_code))
            self.tabs.setCurrentWidget(self.tab_log)
        else:
            self.status_label.setText(self._tr("status_cut_batch_done", ok=ok, failed=failed))
            if failed > 0 and ok == 0:
                self.tabs.setCurrentWidget(self.tab_log)
        self._save_settings()
        self._update_gap_selection()

    # ------------------------------------------------------------- scanning
    def _append_log(self, line: str) -> None:
        self.log.appendPlainText(line)
        sb = self.log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _cleanup_paths_file(self) -> None:
        if self._paths_file:
            try:
                os.remove(self._paths_file)
            except OSError:
                pass
            self._paths_file = None

    def start_scan(self) -> None:
        if self.running:
            return
        folder = self.path_edit.text().strip()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(self, self._tr("dlg_bad_folder_title"), self._tr("dlg_bad_folder_body"))
            return
        total_files = self.input_table.rowCount()
        if total_files == 0:
            QMessageBox.warning(self, self._tr("dlg_no_files_title"), self._tr("dlg_no_files_body"))
            return
        selected = self._checked_files()
        if not selected:
            QMessageBox.warning(self, self._tr("dlg_no_sel_title"), self._tr("dlg_no_sel_body"))
            self.tabs.setCurrentWidget(self.tab_inputs)
            return
        if not SCRIPT.is_file():
            QMessageBox.critical(
                self, self._tr("dlg_script_missing_title"),
                self._tr("dlg_script_missing_body", path=SCRIPT))
            return

        self._save_settings()
        minutes = int(self.spin_min.value())
        self._cleanup_paths_file()
        try:
            fd, paths_file = tempfile.mkstemp(prefix="meeting-silence-paths-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(selected) + "\n")
        except OSError as exc:
            QMessageBox.critical(
                self, self._tr("dlg_temp_err_title"), self._tr("dlg_temp_err_body", err=exc))
            return
        self._paths_file = paths_file
        args = [
            "-u", str(SCRIPT), "scan",
            "--min-silence", f"{minutes}m",
            "--lang", self.lang,
            "--paths-file", paths_file,
        ]
        self.out_buf = ""
        self.cancelling = False
        self.log.clear()
        self._append_log(
            f"$ python silence_tool.py scan --min-silence {minutes}m "
            f"--paths-file <{len(selected)} of {total_files} selected files> "
            "(auto workers / RAM-aware)")
        self._append_log("")

        self._start_cli("scan", args, self._on_scan_finished,
                        status=self._tr("status_scanning_search"))

    def _start_cli(self, mode: str, cmd_args: list[str], on_finished,
                   *, status: str) -> None:
        self.proc = self._make_qprocess()
        self.proc.readyReadStandardOutput.connect(self._on_proc_output)
        self.proc.finished.connect(on_finished)
        self.proc.errorOccurred.connect(self._on_proc_error)
        self.proc_mode = mode
        self._set_running(True)
        self.progress.setRange(0, 0)
        self.status_label.setText(status)
        self.proc.start(sys.executable, cmd_args)

    def _kill_proc_tree(self) -> None:
        self._kill_qprocess_tree(self.proc)

    def _kill_all_cut_procs(self) -> None:
        for job in list(self._cut_jobs.values()):
            self._kill_qprocess_tree(job.get("proc"))
        self._kill_qprocess_tree(self._report_proc)

    def _set_running(self, running: bool) -> None:
        self.running = running
        self.browse_btn.setEnabled(not running)
        self.spin_min.setEnabled(not running)
        self.lang_combo.setEnabled(not running)
        self.follow_shortcuts_cb.setEnabled(not running)
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self._update_checked_count()
        self._update_gap_selection()

    def _on_proc_output(self) -> None:
        if self.proc is None:
            return
        raw = bytes(self.proc.readAllStandardOutput())
        if not raw:
            return
        self.out_buf += raw.decode("utf-8", "replace")
        while "\n" in self.out_buf:
            line, self.out_buf = self.out_buf.split("\n", 1)
            self._handle_line(line.rstrip("\r"))

    def _handle_line(self, line: str) -> None:
        self._append_log(line)
        m = re.match(r"^\[(\d+)/(\d+)\]\s+(OK|FAIL)\b", line)
        if m:
            i, n = int(m.group(1)), int(m.group(2))
            self.progress.setRange(0, n)
            self.progress.setValue(i)
            self.status_label.setText(self._tr("status_progress", i=i, n=n))
            return
        m = re.match(r"^Discovered (\d+) media files", line)
        if m:
            self.status_label.setText(self._tr("status_discovered", n=int(m.group(1))))
            return
        m = re.match(r"^Already analyzed: (\d+) \| To analyze: (\d+)(?: \| workers: (\d+))?", line)
        if m:
            cached, pending = int(m.group(1)), int(m.group(2))
            workers = int(m.group(3)) if m.group(3) else 0
            if pending > 0:
                self.progress.setRange(0, pending)
                self.progress.setValue(0)
                w_txt = self._tr("status_workers_txt", w=workers) if workers else ""
                self.status_label.setText(self._tr(
                    "status_pending", pending=pending, w_txt=w_txt, cached=cached))
            else:
                self.progress.setRange(0, 1)
                self.progress.setValue(1)
                self.status_label.setText(self._tr("status_all_cached"))
            return
        if line.startswith("Analysis done"):
            self.progress.setRange(0, 1)
            self.progress.setValue(1)
            self.status_label.setText(self._tr("status_analysis_done"))
            return
        if self.proc_mode == "cut":
            if line.startswith("Re-analyzing updated file"):
                self.status_label.setText(self._tr("status_cut_reanalyze"))
            elif line.startswith("Updated analysis saved"):
                self.status_label.setText(self._tr("status_cut_saved"))

    def _on_proc_error(self, err) -> None:
        if err == QProcess.FailedToStart:
            self._cleanup_paths_file()
            self.cancelling = False
            self.proc_mode = None
            self._set_running(False)
            self.stop_btn.setEnabled(False)
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.status_label.setText(self._tr("status_start_failed"))
            if self.proc is not None:
                self.proc.deleteLater()
                self.proc = None

    def stop_scan(self) -> None:
        if not self.running:
            return
        if self.proc_mode == "cut":
            self.cancelling = True
            self.stop_btn.setEnabled(False)
            self._cut_queue.clear()
            self._report_dirty = False
            self.status_label.setText(self._tr("status_stopping_cut"))
            self._kill_all_cut_procs()
            self._maybe_finish_cut_batch()
            return
        if self.proc is None:
            return
        self.cancelling = True
        self.stop_btn.setEnabled(False)
        self.status_label.setText(self._tr("status_stopping_scan"))
        self._kill_proc_tree()

    def _rebuild_report_after_cancel(self) -> None:
        """Rebuild reports so files completed since the last periodic rebuild show up."""
        try:
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            subprocess.run(
                [sys.executable, "-u", str(SCRIPT), "report",
                 "--min-silence", f"{int(self.spin_min.value())}m",
                 "--lang", self.lang],
                cwd=str(APP_DIR), env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass

    def _on_scan_finished(self, exit_code: int, exit_status) -> None:
        if self.proc is not None:
            self._on_proc_output()
            if self.out_buf.strip():
                self._handle_line(self.out_buf.rstrip("\r"))
                self.out_buf = ""
        self._cleanup_paths_file()
        cancelled = self.cancelling
        self.cancelling = False
        self.proc_mode = None
        self._set_running(False)
        self.stop_btn.setEnabled(False)

        if cancelled:
            self._rebuild_report_after_cancel()
            self.load_report()
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.status_label.setText(self._tr("status_scan_cancelled"))
            self.tabs.setCurrentWidget(self.tab_results)
        else:
            if exit_status == QProcess.NormalExit and exit_code == 0:
                self._gap_overrides.clear()
            self.load_report()
            if exit_status == QProcess.NormalExit and exit_code == 0:
                self.progress.setRange(0, 1)
                self.progress.setValue(1)
                s = (self.report or {}).get("summary") or {}
                p = (self.report or {}).get("params") or {}
                msg = self._tr(
                    "status_scan_done",
                    total=int(s.get("total_files", 0)),
                    ok=int(s.get("files_ok", 0)),
                    min_label=fmt_gap_label(float(p.get("min_silence", DEFAULT_MIN_SILENCE) or DEFAULT_MIN_SILENCE), self.lang),
                )
                errs = int(s.get("errors", 0) or 0)
                if errs:
                    msg += self._tr("status_scan_done_errs", n=errs)
                self.status_label.setText(msg)
                self.tabs.setCurrentWidget(self.tab_results)
            else:
                self.status_label.setText(self._tr("status_scan_failed", code=exit_code))
                self.tabs.setCurrentWidget(self.tab_log)
        self._save_settings()
        if self.proc is not None:
            self.proc.deleteLater()
            self.proc = None

    # ------------------------------------------------------------- actions
    def play_gap(self, path: str, start: float) -> None:
        """Open the media file in VLC (preferred) starting at the gap's start time."""
        if not path or not Path(path).is_file():
            QMessageBox.warning(
                self, self._tr("dlg_file_missing_title"),
                self._tr("dlg_file_missing_play", path=path))
            return
        ok, player_name, exact = launch_player(path, start)
        if not ok:
            QMessageBox.warning(
                self, self._tr("dlg_play_fail_title"), self._tr("dlg_play_fail_body"))
            return
        if self.running:
            return
        name = os.path.basename(path)
        if exact:
            self.status_label.setText(
                self._tr("status_play_exact", name=name, time=fmt_clock(start), player=player_name))
        else:
            self.status_label.setText(
                self._tr("status_play_default", name=name, time=fmt_clock(start)))

    def open_report(self) -> None:
        if REPORT_HTML.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(REPORT_HTML)))
        else:
            QMessageBox.information(
                self, self._tr("dlg_no_report_title"), self._tr("dlg_no_report_body"))

    def open_reports_dir(self) -> None:
        if REPORTS_DIR.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(REPORTS_DIR)))

    # ------------------------------------------------------------- events
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:
        if self.running:
            event.ignore()
            return
        for url in event.mimeData().urls():
            if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                self._set_folder(url.toLocalFile())
                self._save_settings()
                self.tabs.setCurrentWidget(self.tab_inputs)
                event.acceptProposedAction()
                return
        event.ignore()

    def closeEvent(self, event) -> None:
        if self.running and (self.proc is not None or self._cut_busy()):
            what = self._tr("what_cut") if self.proc_mode == "cut" else self._tr("what_scan")
            ans = QMessageBox.question(
                self, self._tr("dlg_close_title", what=what),
                self._tr("dlg_close_body", what=what),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                event.ignore()
                return
            self.cancelling = True
            self._cut_queue.clear()
            self._report_dirty = False
            self._kill_proc_tree()
            self._kill_all_cut_procs()
        self._watch_timer.stop()
        for th in list(self._discover_threads):
            th.wait(500)
        self._save_settings()
        event.accept()


def main() -> int:
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName("MeetingSilenceTool")
    app.setOrganizationName("MeetingSilenceTool")
    app.setStyle("Fusion")
    saved_settings = QSettings("MeetingSilenceTool", "MeetingSilenceTool")
    saved_lang = normalize_lang(saved_settings.value("language", DEFAULT_LANG))
    saved_theme = _normalize_theme(saved_settings.value("theme", DEFAULT_THEME))
    app.setLayoutDirection(Qt.RightToLeft if is_rtl(saved_lang) else Qt.LeftToRight)
    if ICON_PATH.is_file():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    app.setFont(QFont("Segoe UI", 9))
    app.setStyleSheet(_build_style(saved_theme))

    win = MainWindow()
    folder_arg = next((a for a in sys.argv[1:] if not a.startswith("-") and Path(a).is_dir()), None)
    if folder_arg:
        win._set_folder(folder_arg)
        win.tabs.setCurrentWidget(win.tab_inputs)
    win.show()
    if "--smoke" in sys.argv:
        QTimer.singleShot(500, app.quit)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
