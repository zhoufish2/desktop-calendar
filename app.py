from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
import uuid
from datetime import date, timedelta
from tkinter import filedialog, messagebox
from typing import Any

import pystray
from PIL import Image, ImageDraw

import calendar_sync as cs

# Palette
BG = "#181A20"
SURFACE = "#222630"
SURFACE_DONE = "#1E2623"
HOVER = "#2A2F3C"
BORDER = "#2C3140"
ACCENT = "#4F8CFF"
ACCENT_SOFT = "#223452"
DONE = "#34C759"
DONE_SOFT = "#1F3627"
TEXT = "#F2F4F8"
MUTED = "#8E96A8"
DANGER = "#FF5C5C"
DANGER_BG = "#382024"
FONT = "Microsoft YaHei UI"

OPACITY_STEPS = [1.0, 0.92, 0.82, 0.70]
WEEKDAYS_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

EXPANDED_W, EXPANDED_H = 344, 476
PILL_W, PILL_H = 192, 44

SYNC_INTERVAL_OPTIONS: list[tuple[int, str]] = [
    (0, "仅手动"),
    (5, "5分钟"),
    (10, "10分钟"),
    (30, "30分钟"),
    (60, "60分钟"),
]
VALID_SYNC_INTERVALS = {mins for mins, _label in SYNC_INTERVAL_OPTIONS}
AUTO_SYNC_MS = 600_000  # 10 min default
ROLLOVER_MS = 60_000  # 1 min


def _create_tray_image() -> Image.Image:
    """Render a crisp 64x64 rounded calendar badge icon for the Windows system tray."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 6, 60, 60], radius=12, fill="#1E2330", outline="#3A4256", width=2)
    draw.rounded_rectangle([4, 6, 60, 22], radius=12, fill="#4F8CFF")
    draw.rectangle([4, 14, 60, 22], fill="#4F8CFF")
    draw.rounded_rectangle([17, 2, 23, 12], radius=2, fill="#F2F4F8")
    draw.rounded_rectangle([41, 2, 47, 12], radius=2, fill="#F2F4F8")
    draw.line([(19, 39), (28, 48), (46, 30)], fill="#34C759", width=5, joint="curve")
    return img


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _apply_win11_rounded_corners(window: tk.Misc) -> None:
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        val = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(val), 4)
    except Exception:
        pass


class ScrollableFrame(tk.Frame):
    def __init__(self, parent: tk.Misc, bg: str = BG, bar_width: int = 6) -> None:
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.scrollbar = tk.Scrollbar(
            self,
            orient="vertical",
            command=self.canvas.yview,
            bg=SURFACE,
            troughcolor=BG,
            activebackground=HOVER,
            width=bar_width,
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        self.inner = tk.Frame(self.canvas, bg=bg, highlightthickness=0, bd=0)
        self._window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")

        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._scrollbar_shown = False

        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_mousewheel)
        self.canvas.bind("<Leave>", self._unbind_mousewheel)

    def _on_inner_configure(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._update_scrollbar()

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._window_id, width=event.width)
        self._update_scrollbar()

    def _update_scrollbar(self) -> None:
        bbox = self.canvas.bbox("all")
        if not bbox:
            return
        content_h = bbox[3] - bbox[1]
        canvas_h = self.canvas.winfo_height()
        need = content_h > canvas_h + 2
        if need and not self._scrollbar_shown:
            self.scrollbar.pack(side="right", fill="y", padx=(2, 0))
            self._scrollbar_shown = True
        elif not need and self._scrollbar_shown:
            self.scrollbar.pack_forget()
            self._scrollbar_shown = False

    def _on_mousewheel(self, event: tk.Event) -> None:
        bbox = self.canvas.bbox("all")
        if not bbox or (bbox[3] - bbox[1]) <= self.canvas.winfo_height():
            return
        delta = int(-1 * (event.delta / 120)) if event.delta else 0
        if delta:
            self.canvas.yview_scroll(delta, "units")

    def _bind_mousewheel(self, _event: tk.Event) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    def _unbind_mousewheel(self, _event: tk.Event) -> None:
        self.canvas.unbind_all("<MouseWheel>")


class SourcesDialog(tk.Toplevel):
    """Manage .ics URL subscriptions and local .ics calendar files."""

    def __init__(self, app: CheckinWidgetApp) -> None:
        super().__init__(app.root)
        self.app = app
        self.title("日历源设置 (.ics)")
        self.configure(bg=BG)
        self.attributes("-topmost", True)
        self.resizable(True, True)
        self.minsize(app.px(400), app.px(460))
        self.transient(app.root)

        w, h = app.px(470), app.px(540)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        rx = app.root.winfo_x()
        ry = app.root.winfo_y()
        x = max(20, min(rx - 48, sw - w - 20))
        y = max(20, min(ry + 24, sh - h - 40))
        self.geometry(f"{w}x{h}+{x}+{y}")

        self._build_ui()
        self._render_sources()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.grab_set()
        self.after(10, lambda: _apply_win11_rounded_corners(self))

    def _build_ui(self) -> None:
        header = tk.Frame(self, bg=BG)
        header.pack(side="top", fill="x", padx=16, pady=(14, 8))
        tk.Label(
            header,
            text="日历源设置 (.ics 链接 / 本地文件)",
            bg=BG,
            fg=TEXT,
            font=(FONT, 11, "bold"),
        ).pack(side="left")

        # Pack fixed bottom sections BEFORE the expanding scroll list so they are never clipped.
        footer = tk.Frame(self, bg=BG)
        footer.pack(side="bottom", fill="x", padx=16, pady=(0, 12))
        tk.Label(
            footer,
            text="支持 https:// / webcal:// 链接或本地 .ics 文件",
            bg=BG,
            fg=MUTED,
            font=(FONT, 8),
        ).pack(side="left")
        tk.Button(
            footer,
            text="完成",
            command=self._close,
            bg=SURFACE,
            fg=TEXT,
            activebackground=HOVER,
            activeforeground=TEXT,
            relief="flat",
            font=(FONT, 9),
            padx=14,
            pady=3,
            cursor="hand2",
        ).pack(side="right")

        sys_card = tk.Frame(self, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        sys_card.pack(side="bottom", fill="x", padx=16, pady=(0, 10))
        self.autostart_btn = tk.Button(
            sys_card,
            text="",
            command=self._toggle_autostart,
            bg=SURFACE,
            fg=TEXT,
            activebackground=HOVER,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            font=(FONT, 9),
            anchor="w",
            padx=12,
            pady=7,
            cursor="hand2",
        )
        self.autostart_btn.pack(fill="x")
        self._refresh_autostart_btn()

        tk.Frame(sys_card, bg=BORDER, height=1).pack(fill="x", padx=12)
        interval_row = tk.Frame(sys_card, bg=SURFACE)
        interval_row.pack(fill="x", padx=12, pady=8)
        tk.Label(
            interval_row,
            text="刷新频率",
            bg=SURFACE,
            fg=MUTED,
            font=(FONT, 9),
        ).pack(side="left", padx=(0, 8))
        self._interval_btns: dict[int, tk.Button] = {}
        for mins, label in SYNC_INTERVAL_OPTIONS:
            btn = tk.Button(
                interval_row,
                text=label,
                command=lambda m=mins: self._select_sync_interval(m),
                relief="flat",
                bd=0,
                font=(FONT, 8),
                padx=6,
                pady=3,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 4))
            self._interval_btns[mins] = btn
        self._refresh_interval_btns()

        form = tk.Frame(self, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        form.pack(side="bottom", fill="x", padx=16, pady=(0, 10))

        tk.Label(
            form,
            text="添加新日历源",
            bg=SURFACE,
            fg=TEXT,
            font=(FONT, 9, "bold"),
        ).pack(anchor="w", padx=12, pady=(10, 6))

        name_row = tk.Frame(form, bg=SURFACE)
        name_row.pack(fill="x", padx=12, pady=(0, 6))
        tk.Label(name_row, text="名称", bg=SURFACE, fg=MUTED, font=(FONT, 9), width=6, anchor="w").pack(side="left")
        self.name_var = tk.StringVar()
        tk.Entry(
            name_row,
            textvariable=self.name_var,
            bg=BG,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=(FONT, 9),
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
        ).pack(side="left", fill="x", expand=True, ipady=4)

        loc_row = tk.Frame(form, bg=SURFACE)
        loc_row.pack(fill="x", padx=12, pady=(0, 8))
        tk.Label(loc_row, text="地址", bg=SURFACE, fg=MUTED, font=(FONT, 9), width=6, anchor="w").pack(side="left")
        self.loc_var = tk.StringVar()
        tk.Entry(
            loc_row,
            textvariable=self.loc_var,
            bg=BG,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=(FONT, 9),
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
        ).pack(side="left", fill="x", expand=True, ipady=4)

        btn_row = tk.Frame(form, bg=SURFACE)
        btn_row.pack(fill="x", padx=12, pady=(0, 10))
        tk.Button(
            btn_row,
            text="浏览本地 .ics",
            command=self._browse_local,
            bg=HOVER,
            fg=TEXT,
            activebackground=BORDER,
            activeforeground=TEXT,
            relief="flat",
            font=(FONT, 9),
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            btn_row,
            text="添加并同步",
            command=self._add_source,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground="#3A75E8",
            activeforeground="#FFFFFF",
            relief="flat",
            font=(FONT, 9, "bold"),
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        sep = tk.Frame(self, bg=BORDER, height=1)
        sep.pack(side="bottom", fill="x", padx=16, pady=(0, 10))

        list_wrap = tk.Frame(self, bg=BG)
        list_wrap.pack(side="top", fill="both", expand=True, padx=16, pady=(0, 10))
        self.sources_scroll = ScrollableFrame(list_wrap, bg=BG, bar_width=self.app.px(6))
        self.sources_scroll.canvas.configure(height=self.app.px(130))
        self.sources_scroll.pack(fill="both", expand=True)

    def _render_sources(self) -> None:
        inner = self.sources_scroll.inner
        for w in inner.winfo_children():
            w.destroy()

        sources = self.app.state.get("sources", [])
        if not sources:
            tk.Label(
                inner,
                text="暂无日历源，请在下方添加 .ics 订阅链接或本地文件",
                bg=BG,
                fg=MUTED,
                font=(FONT, 9),
                pady=20,
            ).pack(fill="x")
            return

        for src in sources:
            card = tk.Frame(inner, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
            card.pack(fill="x", pady=(0, 6))

            enabled = bool(src.get("enabled", True))
            sid = src["id"]
            toggle_btn = tk.Button(
                card,
                text="☑" if enabled else "☐",
                command=lambda i=sid: self._toggle_source(i),
                bg=SURFACE,
                fg=DONE if enabled else MUTED,
                activebackground=SURFACE,
                activeforeground=TEXT,
                relief="flat",
                font=(FONT, 12),
                bd=0,
                cursor="hand2",
            )
            toggle_btn.pack(side="left", padx=(8, 4), pady=6)

            info = tk.Frame(card, bg=SURFACE)
            info.pack(side="left", fill="both", expand=True, pady=6)
            tk.Label(
                info,
                text=str(src.get("name") or "未命名日历"),
                bg=SURFACE,
                fg=TEXT if enabled else MUTED,
                font=(FONT, 9, "bold"),
                anchor="w",
            ).pack(fill="x")
            loc_text = str(src.get("location", ""))
            if len(loc_text) > 46:
                loc_text = loc_text[:43] + "..."
            tk.Label(
                info,
                text=loc_text,
                bg=SURFACE,
                fg=MUTED,
                font=(FONT, 8),
                anchor="w",
            ).pack(fill="x")

            tk.Button(
                card,
                text="删除",
                command=lambda i=sid: self._delete_source(i),
                bg=SURFACE,
                fg=DANGER,
                activebackground=DANGER_BG,
                activeforeground=DANGER,
                relief="flat",
                font=(FONT, 8),
                padx=8,
                pady=2,
                cursor="hand2",
            ).pack(side="right", padx=(4, 8))

    def _browse_local(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="选择本地 .ics 日历文件",
            filetypes=[("iCalendar 文件", "*.ics"), ("所有文件", "*.*")],
        )
        if path:
            self.loc_var.set(path)
            if not self.name_var.get().strip():
                self.name_var.set(os.path.splitext(os.path.basename(path))[0])

    def _add_source(self) -> None:
        raw_loc = self.loc_var.get().strip()
        if not raw_loc:
            messagebox.showwarning("提示", "请输入 .ics 订阅链接或选择本地文件。", parent=self)
            return
        name = self.name_var.get().strip()
        if not name:
            if raw_loc.lower().startswith(("http://", "https://", "webcal://", "webcals://")):
                name = "订阅日历"
            else:
                name = os.path.splitext(os.path.basename(raw_loc))[0] or "本地日历"

        self.app.state.setdefault("sources", []).append(
            {
                "id": uuid.uuid4().hex[:8],
                "name": name,
                "location": raw_loc,
                "enabled": True,
            }
        )
        cs.save_state(self.app.state, self.app.state_path)
        self.name_var.set("")
        self.loc_var.set("")
        self._render_sources()
        self.app.sync_now(background=True)

    def _toggle_source(self, source_id: str) -> None:
        for src in self.app.state.get("sources", []):
            if src.get("id") == source_id:
                src["enabled"] = not bool(src.get("enabled", True))
                break
        cs.save_state(self.app.state, self.app.state_path)
        self._render_sources()
        self.app.sync_now(background=True)

    def _delete_source(self, source_id: str) -> None:
        self.app.state["sources"] = [
            s for s in self.app.state.get("sources", []) if s.get("id") != source_id
        ]
        cs.save_state(self.app.state, self.app.state_path)
        self._render_sources()
        self.app.sync_now(background=True)

    def _refresh_autostart_btn(self) -> None:
        if not hasattr(self, "autostart_btn"):
            return
        enabled = cs.is_autostart_enabled()
        self.autostart_btn.configure(
            text=f"{'☑' if enabled else '☐'}  开机自动启动悬浮窗",
            fg=DONE if enabled else MUTED,
        )

    def _toggle_autostart(self) -> None:
        self.app.toggle_autostart()
        self._refresh_autostart_btn()

    def _refresh_interval_btns(self) -> None:
        if not hasattr(self, "_interval_btns"):
            return
        cur = self.app.sync_interval_min
        for mins, btn in self._interval_btns.items():
            active = mins == cur
            btn.configure(
                bg=ACCENT_SOFT if active else BG,
                fg=ACCENT if active else MUTED,
                activebackground=ACCENT_SOFT,
                activeforeground=ACCENT,
                font=(FONT, 8, "bold") if active else (FONT, 8),
            )

    def _select_sync_interval(self, minutes: int) -> None:
        self.app.set_sync_interval(minutes)
        self._refresh_interval_btns()

    def _close(self) -> None:
        self.app._sources_dialog = None
        self.destroy()


class CheckinWidgetApp:
    def __init__(
        self,
        state_path: str = cs.DEFAULT_STATE_PATH,
        base_dir: str = cs.APP_DIR,
        headless_test: bool = False,
    ) -> None:
        self.state_path = state_path
        self.cache_path = os.path.join(
            os.path.dirname(os.path.abspath(self.state_path)), "ics_cache.json"
        )
        self.base_dir = base_dir
        self.headless_test = headless_test

        self.state = cs.load_state(self.state_path)

        self.today_anchor: date = date.today()
        self.current_date: date = self.today_anchor
        self.items: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.syncing = False
        self._pending_resync = False
        self._pending_force = False
        self._sync_queue: queue.Queue[tuple[date, list[dict[str, Any]], list[str], dict[str, Any]]] = queue.Queue()
        self._sources_dialog: SourcesDialog | None = None
        self._tray: pystray.Icon | None = None
        self._visible = True

        self._drag_start_x = 0
        self._drag_start_y = 0
        self._win_start_x = 0
        self._win_start_y = 0
        self._dragging = False
        self._timers: list[str] = []
        self._auto_sync_timer: str | None = None

        raw_interval = self.state["ui"].get("sync_interval_min", 10)
        try:
            interval_int = int(raw_interval)
        except (TypeError, ValueError):
            interval_int = 10
        self.sync_interval_min = interval_int if interval_int in VALID_SYNC_INTERVALS else 10

        if not headless_test:
            _enable_dpi_awareness()

        self.root = tk.Tk()
        try:
            self.dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        except Exception:
            self.dpi_scale = 1.0
        self.min_w, self.min_h = self.px(300), self.px(340)
        self.pill_w, self.pill_h = self.px(236), self.px(46)

        ui = self.state["ui"]
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        max_w = max(self.min_w, sw - 20)
        max_h = max(self.min_h, sh - 40)
        saved_w = ui.get("w")
        saved_h = ui.get("h")
        default_w = int(saved_w) if isinstance(saved_w, (int, float)) else self.px(364)
        default_h = int(saved_h) if isinstance(saved_h, (int, float)) else self.px(530)
        self.exp_w = max(self.min_w, min(default_w, max_w))
        self.exp_h = max(self.min_h, min(default_h, max_h))
        self._resizing = False
        self._resize_edge = ""
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_win_x = 0
        self._resize_win_y = 0
        self._resize_win_w = self.exp_w
        self._resize_win_h = self.exp_h

        if headless_test:
            self.root.withdraw()
        self.root.title("日程打卡悬浮窗")
        self.root.overrideredirect(True)
        self.root.configure(bg=BG)

        self.topmost = bool(ui.get("topmost", True))
        self.opacity = float(ui.get("opacity", 0.94))
        self.collapsed = bool(ui.get("collapsed", False))

        self.root.attributes("-topmost", self.topmost)
        self.root.attributes("-alpha", self.opacity)

        # Outer border frame for crisp edge contrast
        self.shell = tk.Frame(
            self.root,
            bg=BG,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.shell.pack(fill="both", expand=True)

        self._build_expanded_view()
        self._build_pill_view()
        self._apply_mode(save=False)
        self._place_initial_window()

        self.root.update_idletasks()
        if not headless_test:
            _apply_win11_rounded_corners(self.root)
            self._schedule_timers()
            self._start_tray()
            self.sync_now(background=True)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray if not headless_test else self.quit_app)

    def px(self, val: int) -> int:
        return int(round(val * self.dpi_scale))

    def _place_initial_window(self) -> None:
        w, h = (self.pill_w, self.pill_h) if self.collapsed else (self.exp_w, self.exp_h)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        saved_x = self.state["ui"].get("x")
        saved_y = self.state["ui"].get("y")
        if isinstance(saved_x, (int, float)) and isinstance(saved_y, (int, float)):
            x, y = int(saved_x), int(saved_y)
        else:
            x, y = sw - w - self.px(24), self.px(56)
        x, y = self._clamp_pos(x, y, w, h)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _clamp_pos(self, x: int, y: int, w: int, h: int) -> tuple[int, int]:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, min(x, max(0, sw - w)))
        y = max(0, min(y, max(0, sh - h)))
        return x, y

    def _save_geometry(self) -> None:
        if self.headless_test:
            return
        self.state["ui"]["x"] = int(self.root.winfo_x())
        self.state["ui"]["y"] = int(self.root.winfo_y())
        self.state["ui"]["w"] = int(self.exp_w)
        self.state["ui"]["h"] = int(self.exp_h)
        cs.save_state(self.state, self.state_path)

    def _clamp_size(self, w: int, h: int) -> tuple[int, int]:
        max_w = max(self.min_w, self.root.winfo_screenwidth() - 20)
        max_h = max(self.min_h, self.root.winfo_screenheight() - 40)
        return max(self.min_w, min(int(w), max_w)), max(self.min_h, min(int(h), max_h))

    def resize_expanded(self, width: int, height: int) -> tuple[int, int]:
        nw, nh = self._clamp_size(width, height)
        self.exp_w, self.exp_h = nw, nh
        if not self.collapsed:
            nx, ny = self._clamp_pos(self.root.winfo_x(), self.root.winfo_y(), nw, nh)
            self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")
            self.error_lbl.configure(wraplength=max(self.px(160), nw - self.px(48)))
        self.state["ui"]["w"] = int(nw)
        self.state["ui"]["h"] = int(nh)
        if self.headless_test:
            cs.save_state(self.state, self.state_path)
        else:
            self._save_geometry()
        return self.exp_w, self.exp_h

    def _build_resize_grips(self) -> None:
        grip = max(5, self.px(5))
        corner = max(12, self.px(14))

        def make_grip(edge: str, cursor: str, widget_cls: type[tk.Widget] = tk.Frame, **kw: Any) -> tk.Widget:
            w = widget_cls(self.expanded_frame, bg=BG, cursor=cursor, **kw)
            w.bind("<ButtonPress-1>", lambda e, ed=edge: self._on_resize_start(ed, e))
            w.bind("<B1-Motion>", lambda e, ed=edge: self._on_resize_motion(ed, e))
            w.bind("<ButtonRelease-1>", self._on_resize_end)
            return w

        w_grip = make_grip("w", "size_we")
        w_grip.place(relx=0, rely=0, relheight=1, width=grip)
        e_grip = make_grip("e", "size_we")
        e_grip.place(relx=1, rely=0, relheight=1, width=grip, anchor="ne")
        s_grip = make_grip("s", "size_ns")
        s_grip.place(relx=0, rely=1, relwidth=1, height=grip, anchor="sw")

        sw_grip = make_grip("sw", "size_ne_sw")
        sw_grip.place(relx=0, rely=1, width=corner, height=corner, anchor="sw")

        se_grip = make_grip(
            "se",
            "size_nw_se",
            widget_cls=tk.Label,
            text="◢",
            fg=MUTED,
            font=(FONT, 7),
            anchor="se",
            padx=1,
            pady=0,
        )
        se_grip.place(relx=1, rely=1, width=corner, height=corner, anchor="se")
        se_grip.bind("<Enter>", lambda _e: se_grip.configure(fg=ACCENT))
        se_grip.bind("<Leave>", lambda _e: se_grip.configure(fg=MUTED))

        sw_grip.lift()
        se_grip.lift()

    def _on_resize_start(self, edge: str, event: tk.Event) -> None:
        self._resizing = True
        self._resize_edge = edge
        self._resize_start_x = event.x_root
        self._resize_start_y = event.y_root
        self._resize_win_x = self.root.winfo_x()
        self._resize_win_y = self.root.winfo_y()
        self._resize_win_w = self.root.winfo_width() or self.exp_w
        self._resize_win_h = self.root.winfo_height() or self.exp_h

    def _on_resize_motion(self, edge: str, event: tk.Event) -> None:
        if not self._resizing:
            return
        dx = event.x_root - self._resize_start_x
        dy = event.y_root - self._resize_start_y
        nx, ny = self._resize_win_x, self._resize_win_y
        nw, nh = self._resize_win_w, self._resize_win_h

        if "e" in edge:
            nw = self._resize_win_w + dx
        if "w" in edge:
            nw = self._resize_win_w - dx
        if "s" in edge:
            nh = self._resize_win_h + dy

        nw, nh = self._clamp_size(nw, nh)
        if "w" in edge:
            nx = self._resize_win_x + (self._resize_win_w - nw)
        nx, ny = self._clamp_pos(nx, ny, nw, nh)

        self.exp_w, self.exp_h = nw, nh
        self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")
        self.error_lbl.configure(wraplength=max(self.px(160), nw - self.px(48)))

    def _on_resize_end(self, _event: tk.Event) -> None:
        if self._resizing:
            self._resizing = False
            self._save_geometry()

    def _bind_drag(self, widget: tk.Misc) -> None:
        widget.bind("<ButtonPress-1>", self._on_drag_start, add="+")
        widget.bind("<B1-Motion>", self._on_drag_motion, add="+")
        widget.bind("<ButtonRelease-1>", self._on_drag_end, add="+")

    def _on_drag_start(self, event: tk.Event) -> None:
        self._dragging = True
        self._drag_start_x = event.x_root
        self._drag_start_y = event.y_root
        self._win_start_x = self.root.winfo_x()
        self._win_start_y = self.root.winfo_y()

    def _on_drag_motion(self, event: tk.Event) -> None:
        if not self._dragging:
            return
        nx = self._win_start_x + (event.x_root - self._drag_start_x)
        ny = self._win_start_y + (event.y_root - self._drag_start_y)
        w, h = self.root.winfo_width(), self.root.winfo_height()
        nx, ny = self._clamp_pos(nx, ny, w, h)
        self.root.geometry(f"+{nx}+{ny}")

    def _on_drag_end(self, _event: tk.Event) -> None:
        if self._dragging:
            self._dragging = False
            self._save_geometry()

    def _make_icon_btn(
        self,
        parent: tk.Misc,
        text: str,
        command: Any,
        fg: str = MUTED,
        hover_fg: str = TEXT,
        hover_bg: str = HOVER,
        font_size: int = 10,
        padx: int = 5,
        pady: int = 2,
        bg: str = BG,
    ) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover_bg,
            activeforeground=hover_fg,
            relief="flat",
            bd=0,
            font=(FONT, font_size),
            padx=self.px(padx),
            pady=self.px(pady),
            cursor="hand2",
        )
        btn.bind("<Enter>", lambda _e: btn.configure(bg=hover_bg, fg=hover_fg))
        btn.bind("<Leave>", lambda _e: btn.configure(bg=self._icon_bg(btn, bg), fg=self._icon_color(btn, fg)))
        return btn

    def _icon_bg(self, btn: tk.Button, default_bg: str) -> str:
        if btn is getattr(self, "pin_btn", None):
            return ACCENT_SOFT if self.topmost else BG
        return default_bg

    def _icon_color(self, btn: tk.Button, default_fg: str) -> str:
        if btn is getattr(self, "pin_btn", None):
            return ACCENT if self.topmost else MUTED
        return default_fg

    def _build_expanded_view(self) -> None:
        self.expanded_frame = tk.Frame(self.shell, bg=BG)

        # Row 1: Clean Header (Title + crisp non-overlapping controls)
        header = tk.Frame(self.expanded_frame, bg=BG)
        header.pack(fill="x", padx=self.px(12), pady=(self.px(10), self.px(6)))
        self._bind_drag(header)

        title_lbl = tk.Label(
            header,
            text="日程打卡",
            bg=BG,
            fg=TEXT,
            font=(FONT, 10, "bold"),
        )
        title_lbl.pack(side="left")
        self._bind_drag(title_lbl)
        title_lbl.bind("<Double-Button-1>", self._on_title_double_click)
        self.title_lbl = title_lbl

        btn_bar = tk.Frame(header, bg=BG)
        btn_bar.pack(side="right")

        close_cmd = self.hide_to_tray if not self.headless_test else self.quit_app
        self.close_btn = self._make_icon_btn(
            btn_bar, "×", close_cmd, hover_fg="#FFFFFF", hover_bg=DANGER, font_size=11, padx=6, pady=1
        )
        self.close_btn.pack(side="right")
        self.collapse_btn = self._make_icon_btn(
            btn_bar, "—", lambda: self.set_collapsed(True), font_size=9, padx=5, pady=2
        )
        self.collapse_btn.pack(side="right", padx=(self.px(2), 0))
        self.opacity_btn = self._make_icon_btn(
            btn_bar, "◐", self.cycle_opacity, font_size=9, padx=5, pady=2
        )
        self.opacity_btn.pack(side="right", padx=(self.px(2), 0))
        self.pin_btn = self._make_icon_btn(
            btn_bar,
            "置顶",
            self.toggle_topmost,
            fg=ACCENT if self.topmost else MUTED,
            bg=ACCENT_SOFT if self.topmost else BG,
            font_size=8,
            padx=6,
            pady=2,
        )
        self.pin_btn.pack(side="right", padx=(self.px(3), 0))
        self.settings_btn = self._make_icon_btn(
            btn_bar, "设置", self.open_sources_dialog, font_size=8, padx=6, pady=2
        )
        self.settings_btn.pack(side="right", padx=(self.px(2), 0))
        self.sync_btn = self._make_icon_btn(
            btn_bar, "↻", lambda: self.sync_now(background=True), font_size=10, padx=5, pady=1
        )
        self.sync_btn.pack(side="right")

        # Row 2: Date Switcher Bar (◀  12-27 周日 · 今天  [回今天]  ▶)
        date_bar = tk.Frame(
            self.expanded_frame,
            bg=SURFACE,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        date_bar.pack(fill="x", padx=self.px(12), pady=(0, self.px(8)))

        self.prev_day_btn = tk.Button(
            date_bar,
            text="◀",
            command=lambda: self.change_date(-1),
            bg=SURFACE,
            fg=TEXT,
            activebackground=HOVER,
            activeforeground=ACCENT,
            relief="flat",
            bd=0,
            font=(FONT, 9),
            padx=self.px(8),
            pady=self.px(3),
            cursor="hand2",
        )
        self.prev_day_btn.pack(side="left")

        self.next_day_btn = tk.Button(
            date_bar,
            text="▶",
            command=lambda: self.change_date(1),
            bg=SURFACE,
            fg=TEXT,
            activebackground=HOVER,
            activeforeground=ACCENT,
            relief="flat",
            bd=0,
            font=(FONT, 9),
            padx=self.px(8),
            pady=self.px(3),
            cursor="hand2",
        )
        self.next_day_btn.pack(side="right")

        self.today_btn = tk.Button(
            date_bar,
            text="回今天",
            command=self.go_today,
            bg=ACCENT_SOFT,
            fg=ACCENT,
            activebackground=ACCENT,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            font=(FONT, 8, "bold"),
            padx=self.px(7),
            pady=self.px(2),
            cursor="hand2",
        )

        self.date_lbl = tk.Label(
            date_bar,
            text="",
            bg=SURFACE,
            fg=TEXT,
            font=(FONT, 9, "bold"),
            anchor="center",
        )
        self.date_lbl.pack(side="left", fill="x", expand=True, padx=self.px(4), pady=self.px(3))
        self._bind_drag(self.date_lbl)

        # Row 3: Progress + Import .ics + Sync status
        status_row = tk.Frame(self.expanded_frame, bg=BG)
        status_row.pack(fill="x", padx=self.px(12), pady=(0, self.px(4)))
        self._bind_drag(status_row)

        self.progress_badge = tk.Label(
            status_row,
            text="0/0 已完成",
            bg=ACCENT_SOFT,
            fg=ACCENT,
            font=(FONT, 8, "bold"),
            padx=self.px(7),
            pady=self.px(2),
        )
        self.progress_badge.pack(side="left")

        self.import_ics_btn = tk.Button(
            status_row,
            text="+ 导入 .ics",
            command=self.import_ics_files,
            bg=SURFACE,
            fg=TEXT,
            activebackground=ACCENT,
            activeforeground="#FFFFFF",
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=(FONT, 8),
            padx=self.px(8),
            pady=self.px(1),
            cursor="hand2",
        )
        self.import_ics_btn.pack(side="left", padx=(self.px(6), 0))
        self.import_ics_btn.bind("<Enter>", lambda _e: self.import_ics_btn.configure(bg=HOVER, fg=ACCENT))
        self.import_ics_btn.bind("<Leave>", lambda _e: self.import_ics_btn.configure(bg=SURFACE, fg=TEXT))

        self.sync_status_lbl = tk.Label(
            status_row,
            text="",
            bg=BG,
            fg=MUTED,
            font=(FONT, 8),
        )
        self.sync_status_lbl.pack(side="right")

        bar_h = max(4, self.px(5))
        self.progress_canvas = tk.Canvas(
            self.expanded_frame,
            height=bar_h,
            bg=SURFACE,
            highlightthickness=0,
            bd=0,
        )
        self.progress_canvas.pack(fill="x", padx=self.px(12), pady=(self.px(2), self.px(8)))
        self.progress_canvas.bind("<Configure>", lambda _e: self._render_summary())

        # Error banner (hidden when no errors)
        self.error_banner = tk.Frame(self.expanded_frame, bg=DANGER_BG)
        self.error_lbl = tk.Label(
            self.error_banner,
            text="",
            bg=DANGER_BG,
            fg="#FF9E9E",
            font=(FONT, 8),
            justify="left",
            anchor="w",
            wraplength=self.px(312),
            padx=self.px(8),
            pady=self.px(5),
        )
        self.error_lbl.pack(fill="x")

        # Scrollable task list
        self.list_wrap = tk.Frame(self.expanded_frame, bg=BG)
        self.list_wrap.pack(fill="both", expand=True, padx=self.px(12), pady=(0, self.px(8)))
        self.scroll = ScrollableFrame(self.list_wrap, bg=BG, bar_width=self.px(6))
        self.scroll.pack(fill="both", expand=True)

        # Quick-add footer
        footer = tk.Frame(self.expanded_frame, bg=BG)
        footer.pack(fill="x", padx=self.px(12), pady=(0, self.px(12)))

        self.placeholder = "添加当日待办或每日习惯..."
        self.add_entry = tk.Entry(
            footer,
            bg=SURFACE,
            fg=MUTED,
            insertbackground=TEXT,
            relief="flat",
            font=(FONT, 9),
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        self.add_entry.pack(side="left", fill="x", expand=True, ipady=self.px(4), padx=(0, self.px(6)))
        self.add_entry.insert(0, self.placeholder)
        self.add_entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.add_entry.bind("<FocusOut>", self._on_entry_focus_out)
        self.add_entry.bind("<Return>", lambda _e: self._submit_quick_add(is_daily=False))

        tk.Button(
            footer,
            text="+当日",
            command=lambda: self._submit_quick_add(is_daily=False),
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground="#3A75E8",
            activeforeground="#FFFFFF",
            relief="flat",
            font=(FONT, 8, "bold"),
            padx=self.px(8),
            pady=self.px(4),
            cursor="hand2",
        ).pack(side="left", padx=(0, self.px(4)))

        tk.Button(
            footer,
            text="+每日",
            command=lambda: self._submit_quick_add(is_daily=True),
            bg=SURFACE,
            fg=TEXT,
            activebackground=HOVER,
            activeforeground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=(FONT, 8),
            padx=self.px(8),
            pady=self.px(3),
            cursor="hand2",
        ).pack(side="left")

        self._update_date_label()
        self._build_resize_grips()

    def _build_pill_view(self) -> None:
        self.pill_frame = tk.Frame(self.shell, bg=BG)
        self._bind_drag(self.pill_frame)
        self.pill_frame.bind("<Double-Button-1>", lambda _e: self.set_collapsed(False))

        self.pill_lbl = tk.Label(
            self.pill_frame,
            text="打卡 0/0",
            bg=BG,
            fg=TEXT,
            font=(FONT, 9, "bold"),
            anchor="w",
        )
        self.pill_lbl.pack(side="left", fill="x", expand=True, padx=(self.px(12), self.px(6)))
        self._bind_drag(self.pill_lbl)
        self.pill_lbl.bind("<Double-Button-1>", lambda _e: self.set_collapsed(False))

        expand_btn = tk.Button(
            self.pill_frame,
            text="展开",
            command=lambda: self.set_collapsed(False),
            bg=ACCENT_SOFT,
            fg=ACCENT,
            activebackground=ACCENT,
            activeforeground="#FFFFFF",
            relief="flat",
            font=(FONT, 8, "bold"),
            padx=self.px(10),
            pady=self.px(3),
            cursor="hand2",
        )
        expand_btn.pack(side="right", padx=(0, self.px(8)))

    def _on_entry_focus_in(self, _event: tk.Event) -> None:
        if self.add_entry.get() == self.placeholder:
            self.add_entry.delete(0, "end")
            self.add_entry.configure(fg=TEXT)

    def _on_entry_focus_out(self, _event: tk.Event) -> None:
        if not self.add_entry.get().strip():
            self.add_entry.delete(0, "end")
            self.add_entry.insert(0, self.placeholder)
            self.add_entry.configure(fg=MUTED)

    def _submit_quick_add(self, is_daily: bool) -> None:
        text = self.add_entry.get().strip()
        if not text or text == self.placeholder:
            return
        cs.add_custom_task(
            self.state,
            text,
            is_daily=is_daily,
            target_date=self.current_date,
            state_path=self.state_path,
        )
        self.add_entry.delete(0, "end")
        self.add_entry.configure(fg=TEXT)
        self.sync_now(background=False, force_refresh=False)

    def _update_date_label(self) -> None:
        today = date.today()
        wd = WEEKDAYS_ZH[self.current_date.weekday()]
        delta = (self.current_date - today).days
        if delta == 0:
            tag, fg = "今天", TEXT
        elif delta == 1:
            tag, fg = "明天", ACCENT
        elif delta == 2:
            tag, fg = "后天", ACCENT
        elif delta == -1:
            tag, fg = "昨天", MUTED
        elif delta > 0:
            tag, fg = f"+{delta}天", ACCENT
        else:
            tag, fg = f"{delta}天", MUTED

        fmt = "%m-%d" if self.current_date.year == today.year else "%Y-%m-%d"
        self.date_lbl.configure(text=f"{self.current_date.strftime(fmt)} {wd} · {tag}", fg=fg)

        if delta == 0:
            self.today_btn.pack_forget()
        else:
            if not self.today_btn.winfo_manager():
                self.today_btn.pack(side="right", padx=(0, self.px(4)), before=self.next_day_btn)

    def change_date(self, delta_days: int) -> None:
        self.current_date = self.current_date + timedelta(days=delta_days)
        self._update_date_label()
        self.sync_now(background=not self.headless_test, force_refresh=False)

    def go_today(self) -> None:
        self.current_date = date.today()
        self._update_date_label()
        self.sync_now(background=not self.headless_test, force_refresh=False)

    def _apply_mode(self, save: bool = True) -> None:
        if self.collapsed:
            self.expanded_frame.pack_forget()
            self.pill_frame.pack(fill="both", expand=True)
            w, h = self.pill_w, self.pill_h
        else:
            self.pill_frame.pack_forget()
            self.expanded_frame.pack(fill="both", expand=True)
            w, h = self.exp_w, self.exp_h

        x = self.root.winfo_x()
        y = self.root.winfo_y()
        if x >= 0 and y >= 0:
            nx, ny = self._clamp_pos(x, y, w, h)
            self.root.geometry(f"{w}x{h}+{nx}+{ny}")
        else:
            self.root.geometry(f"{w}x{h}")

        if save:
            self.state["ui"]["collapsed"] = self.collapsed
            if not self.headless_test:
                self.state["ui"]["x"] = int(self.root.winfo_x())
                self.state["ui"]["y"] = int(self.root.winfo_y())
            cs.save_state(self.state, self.state_path)

        if not self.headless_test:
            self.root.after(10, lambda: _apply_win11_rounded_corners(self.root))

    def set_collapsed(self, collapsed: bool) -> None:
        if self.collapsed == collapsed:
            return
        self.collapsed = collapsed
        self._apply_mode(save=True)
        self._render_summary()

    def toggle_topmost(self) -> None:
        self.topmost = not self.topmost
        self.root.attributes("-topmost", self.topmost)
        self.pin_btn.configure(
            fg=ACCENT if self.topmost else MUTED,
            bg=ACCENT_SOFT if self.topmost else BG,
        )
        self.state["ui"]["topmost"] = self.topmost
        cs.save_state(self.state, self.state_path)

    def cycle_opacity(self) -> None:
        cur = self.opacity
        idx = 0
        for i, val in enumerate(OPACITY_STEPS):
            if abs(cur - val) < 0.03:
                idx = (i + 1) % len(OPACITY_STEPS)
                break
        self.opacity = OPACITY_STEPS[idx]
        self.root.attributes("-alpha", self.opacity)
        self.state["ui"]["opacity"] = self.opacity
        cs.save_state(self.state, self.state_path)

    def import_ics_files(self, paths: list[str] | tuple[str, ...] | None = None) -> int:
        if paths is None:
            selected = filedialog.askopenfilenames(
                parent=self.root,
                title="导入本地 .ics 日历文件",
                filetypes=[("iCalendar 文件", "*.ics"), ("所有文件", "*.*")],
            )
            if not selected:
                return 0
            paths = selected

        sources = self.state.setdefault("sources", [])
        imported = 0
        for p in paths:
            if not p:
                continue
            abs_path = os.path.abspath(p)
            norm_new = os.path.normcase(abs_path)
            matched = None
            for src in sources:
                loc = str(src.get("location", "")).strip()
                if loc.lower().startswith(("http://", "https://", "webcal://", "webcals://")):
                    continue
                existing_abs = os.path.normcase(
                    os.path.abspath(os.path.join(self.base_dir, os.path.expanduser(loc)))
                )
                if existing_abs == norm_new:
                    matched = src
                    break
            if matched is not None:
                matched["enabled"] = True
            else:
                name = os.path.splitext(os.path.basename(abs_path))[0] or "导入日历"
                sources.append(
                    {
                        "id": uuid.uuid4().hex[:8],
                        "name": name,
                        "location": abs_path,
                        "enabled": True,
                    }
                )
            imported += 1

        if imported:
            cs.save_state(self.state, self.state_path)
            if self._sources_dialog is not None and self._sources_dialog.winfo_exists():
                self._sources_dialog._render_sources()
            self.sync_now(background=not self.headless_test)
        return imported

    def open_sources_dialog(self) -> None:
        if self._sources_dialog is not None and self._sources_dialog.winfo_exists():
            self._sources_dialog.lift()
            self._sources_dialog.focus_force()
            return
        self._sources_dialog = SourcesDialog(self)

    def sync_now(self, background: bool = True, force_refresh: bool = True) -> None:
        target_d = self.current_date
        if not background:
            items, errors, meta = cs.sync_items_with_meta(
                self.state,
                target_date=target_d,
                base_dir=self.base_dir,
                cache_path=self.cache_path,
                force_refresh=force_refresh,
            )
            self._apply_sync_result(target_d, items, errors, meta)
            return

        if self.syncing:
            self._pending_resync = True
            self._pending_force = self._pending_force or force_refresh
            return
        self.syncing = True
        self._pending_resync = False
        self._pending_force = False
        self.sync_status_lbl.configure(
            text="同步中..." if force_refresh else "加载中...", fg=ACCENT
        )
        state_snapshot = {
            "sources": [dict(s) for s in self.state.get("sources", [])],
            "custom_tasks": [dict(t) for t in self.state.get("custom_tasks", [])],
            "checkins": {k: dict(v) for k, v in self.state.get("checkins", {}).items()},
        }

        def worker() -> None:
            items, errors, meta = cs.sync_items_with_meta(
                state_snapshot,
                target_date=target_d,
                base_dir=self.base_dir,
                cache_path=self.cache_path,
                force_refresh=force_refresh,
            )
            self._sync_queue.put((target_d, items, errors, meta))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(100, self._poll_sync_queue)

    def _poll_sync_queue(self) -> None:
        try:
            target_d, items, errors, meta = self._sync_queue.get_nowait()
        except queue.Empty:
            if self.syncing:
                self.root.after(100, self._poll_sync_queue)
            return
        self.syncing = False
        if self._pending_resync or target_d != self.current_date:
            next_force = self._pending_force
            self._pending_resync = False
            self._pending_force = False
            self.sync_now(background=True, force_refresh=next_force)
            return
        self._apply_sync_result(target_d, items, errors, meta)

    def _apply_sync_result(
        self,
        target_d: date,
        items: list[dict[str, Any]],
        errors: list[str],
        meta: dict[str, Any] | None = None,
    ) -> None:
        # Re-read live checkins so clicks made during network sync are never overwritten
        day_map = self.state.get("checkins", {}).get(target_d.isoformat(), {})
        for item in items:
            ts = day_map.get(item["key"])
            item["checked"] = ts is not None
            item["checked_at"] = ts
        items.sort(key=lambda x: (1 if x.get("checked") else 0, tuple(x["sort_key"])))

        self.items = items
        self.errors = errors
        info = meta or {}
        self._update_date_label()
        if errors:
            self.sync_status_lbl.configure(text="部分同步失败", fg=DANGER)
            self.error_lbl.configure(text="⚠ " + "；".join(errors))
            self.error_banner.pack(fill="x", padx=12, pady=(0, 6), before=self.list_wrap)
        elif info.get("offline_fallback"):
            ts_lbl = info.get("cached_at") or "本地"
            self.sync_status_lbl.configure(text=f"离线缓存 ({ts_lbl})", fg="#F5A623")
            self.error_banner.pack_forget()
        elif info.get("from_cache"):
            ts_lbl = info.get("cached_at") or ""
            self.sync_status_lbl.configure(
                text=f"已缓存 ({ts_lbl})" if ts_lbl else "已缓存", fg=MUTED
            )
            self.error_banner.pack_forget()
        else:
            self.sync_status_lbl.configure(text="已同步 (含后3天缓存)", fg=MUTED)
            self.error_banner.pack_forget()
        self._render_items()
        self._render_summary()

    def toggle_item(self, item_key: str) -> None:
        date_str = self.current_date.isoformat()
        checked, checked_at = cs.toggle_checkin(
            self.state, date_str, item_key, state_path=self.state_path
        )
        for item in self.items:
            if item["key"] == item_key:
                item["checked"] = checked
                item["checked_at"] = checked_at
                break
        self.items.sort(key=lambda x: (1 if x.get("checked") else 0, x["sort_key"]))
        self._render_items()
        self._render_summary()

    def _delete_task(self, task_id: str) -> None:
        if cs.delete_custom_task(self.state, task_id, state_path=self.state_path):
            self.items = [it for it in self.items if it.get("task_id") != task_id]
            self._render_items()
            self._render_summary()

    def _render_summary(self) -> None:
        total = len(self.items)
        done = sum(1 for it in self.items if it.get("checked"))
        all_done = total > 0 and done == total

        if all_done:
            self.progress_badge.configure(text=f"✓ {done}/{total} 全部完成", bg=DONE_SOFT, fg=DONE)
        else:
            self.progress_badge.configure(text=f"{done}/{total} 已完成", bg=ACCENT_SOFT, fg=ACCENT)

        date_tag = "今日" if self.current_date == date.today() else self.current_date.strftime("%m-%d")
        self.pill_lbl.configure(
            text=f"{'✓ ' if all_done else ''}{date_tag}已打卡 {done}/{total}",
            fg=DONE if all_done else TEXT,
        )

        self.progress_canvas.update_idletasks()
        bar_h = max(4, self.px(5))
        cw = max(1, self.progress_canvas.winfo_width())
        self.progress_canvas.delete("all")
        self.progress_canvas.create_rectangle(0, 0, cw, bar_h, fill=SURFACE, outline="")
        if total > 0 and done > 0:
            fw = int(cw * (done / total))
            self.progress_canvas.create_rectangle(
                0, 0, max(4, fw), bar_h, fill=DONE if all_done else ACCENT, outline=""
            )

    def _render_items(self) -> None:
        inner = self.scroll.inner
        for w in inner.winfo_children():
            w.destroy()

        if not self.items:
            empty = tk.Label(
                inner,
                text="该日暂无日程或待办\n点击上方「+ 导入 .ics」或「设置」连接日历\n也可在下方快速添加任务",
                bg=BG,
                fg=MUTED,
                font=(FONT, 9),
                justify="center",
                pady=self.px(44),
            )
            empty.pack(fill="both", expand=True)
            return

        for item in self.items:
            self._render_item_row(inner, item)

    def _render_item_row(self, parent: tk.Misc, item: dict[str, Any]) -> None:
        checked = bool(item.get("checked"))
        key = item["key"]
        row_bg = SURFACE_DONE if checked else SURFACE

        card = tk.Frame(
            parent,
            bg=row_bg,
            highlightthickness=1,
            highlightbackground="#284232" if checked else BORDER,
            cursor="hand2",
        )
        card.pack(fill="x", pady=(0, self.px(6)))

        chk = tk.Label(
            card,
            text="☑" if checked else "☐",
            bg=row_bg,
            fg=DONE if checked else MUTED,
            font=(FONT, 12),
            cursor="hand2",
        )
        chk.pack(side="left", padx=(self.px(10), self.px(8)), pady=self.px(8))

        if item["kind"] == "custom" and item.get("task_id"):
            tid = str(item["task_id"])
            del_btn = tk.Label(
                card,
                text="×",
                bg=row_bg,
                fg=MUTED,
                font=(FONT, 11),
                padx=self.px(8),
                cursor="hand2",
            )
            del_btn.pack(side="right", fill="y")
            del_btn.bind("<Button-1>", lambda _e, i=tid: self._delete_task(i))
            del_btn.bind("<Enter>", lambda _e: del_btn.configure(fg=DANGER))
            del_btn.bind("<Leave>", lambda _e: del_btn.configure(fg=MUTED))

        body = tk.Frame(card, bg=row_bg, cursor="hand2")
        body.pack(side="left", fill="both", expand=True, padx=(0, self.px(10)), pady=self.px(7))

        meta_row = tk.Frame(body, bg=row_bg, cursor="hand2")
        meta_row.pack(fill="x")

        badge_bg = DONE_SOFT if checked else (ACCENT_SOFT if item["kind"] == "ics" else HOVER)
        badge_fg = DONE if checked else (ACCENT if item["kind"] == "ics" else TEXT)
        time_lbl = tk.Label(
            meta_row,
            text=item["time_label"],
            bg=badge_bg,
            fg=badge_fg,
            font=(FONT, 7, "bold"),
            padx=self.px(5),
            pady=self.px(1),
            cursor="hand2",
        )
        time_lbl.pack(side="left")

        if checked and item.get("checked_at"):
            sub_text = f"✓ {item['checked_at']} 已打卡"
        else:
            sub_text = item["source_name"]
        sub_lbl = tk.Label(
            meta_row,
            text=sub_text,
            bg=row_bg,
            fg=DONE if checked else MUTED,
            font=(FONT, 7),
            anchor="e",
            cursor="hand2",
        )
        sub_lbl.pack(side="right", padx=(self.px(6), 0))

        title_font = (FONT, 9, "overstrike") if checked else (FONT, 9)
        title_lbl = tk.Label(
            body,
            text=item["title"],
            bg=row_bg,
            fg=MUTED if checked else TEXT,
            font=title_font,
            justify="left",
            anchor="w",
            wraplength=self.px(268),
            cursor="hand2",
        )
        title_lbl.pack(fill="x", pady=(self.px(4), 0))
        body.bind(
            "<Configure>",
            lambda e, lbl=title_lbl: lbl.configure(wraplength=max(self.px(140), e.width - self.px(4))),
        )

        clickable_widgets = [card, chk, body, meta_row, time_lbl, title_lbl, sub_lbl]

        def on_click(_e: tk.Event, k: str = key) -> None:
            self.toggle_item(k)

        def on_enter(_e: tk.Event) -> None:
            if not checked:
                for cw in clickable_widgets:
                    if cw is time_lbl:
                        continue
                    cw.configure(bg=HOVER)

        def on_leave(_e: tk.Event) -> None:
            if not checked:
                for cw in clickable_widgets:
                    if cw is time_lbl:
                        continue
                    cw.configure(bg=row_bg)

        for cw in clickable_widgets:
            cw.bind("<Button-1>", on_click)
            cw.bind("<Enter>", on_enter)
            cw.bind("<Leave>", on_leave)

    def set_sync_interval(self, minutes: int) -> int:
        val = int(minutes) if minutes in VALID_SYNC_INTERVALS else 10
        self.sync_interval_min = val
        self.state["ui"]["sync_interval_min"] = val
        cs.save_state(self.state, self.state_path)
        self._reschedule_auto_sync()
        return self.sync_interval_min

    def _reschedule_auto_sync(self) -> None:
        if self._auto_sync_timer is not None:
            try:
                self.root.after_cancel(self._auto_sync_timer)
            except Exception:
                pass
            self._auto_sync_timer = None
        if not self.headless_test and self.sync_interval_min > 0:
            self._auto_sync_timer = self.root.after(
                self.sync_interval_min * 60_000, self._on_auto_sync
            )

    def _schedule_timers(self) -> None:
        self._reschedule_auto_sync()
        self._timers.append(self.root.after(ROLLOVER_MS, self._on_rollover_check))

    def _on_auto_sync(self) -> None:
        self._auto_sync_timer = None
        if self.sync_interval_min > 0:
            self.sync_now(background=True)
            self._reschedule_auto_sync()

    def _on_rollover_check(self) -> None:
        today = date.today()
        if today != self.today_anchor:
            if self.current_date == self.today_anchor:
                self.current_date = today
            self.today_anchor = today
            self._update_date_label()
            self.sync_now(background=True)
        self._timers.append(self.root.after(ROLLOVER_MS, self._on_rollover_check))

    def _start_tray(self) -> None:
        if self._tray is not None:
            return
        menu = pystray.Menu(
            pystray.MenuItem(
                "显示 / 隐藏悬浮窗",
                lambda _icon, _item: self.root.after(0, self.toggle_visibility),
                default=True,
            ),
            pystray.MenuItem(
                "展开 / 折叠迷你条",
                lambda _icon, _item: self.root.after(0, lambda: self.set_collapsed(not self.collapsed)),
            ),
            pystray.MenuItem(
                "立即同步日历",
                lambda _icon, _item: self.root.after(0, lambda: self.sync_now(background=True)),
            ),
            pystray.MenuItem(
                "设置...",
                lambda _icon, _item: self.root.after(0, self._open_settings_from_tray),
            ),
            pystray.MenuItem(
                "开机自启",
                lambda _icon, _item: self.root.after(0, self.toggle_autostart),
                checked=lambda _item: cs.is_autostart_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "退出",
                lambda _icon, _item: self.root.after(0, self.quit_app),
            ),
        )
        self._tray = pystray.Icon("ics_checkin_widget", _create_tray_image(), "日程打卡悬浮窗", menu)
        self._tray.run_detached()

    def _open_settings_from_tray(self) -> None:
        if not self._visible:
            self.show_from_tray()
        self.open_sources_dialog()

    def _on_title_double_click(self, _event: tk.Event | None = None) -> str:
        self._dragging = False
        self.hide_to_tray()
        return "break"

    def hide_to_tray(self) -> None:
        self._save_geometry()
        self._visible = False
        self.root.withdraw()

    def show_from_tray(self) -> None:
        self._visible = True
        self.root.deiconify()
        self.root.attributes("-topmost", self.topmost)
        self.root.lift()
        if not self.headless_test:
            self.root.after(10, lambda: _apply_win11_rounded_corners(self.root))

    def toggle_visibility(self) -> None:
        if self._visible:
            self.hide_to_tray()
        else:
            self.show_from_tray()

    def toggle_autostart(self) -> bool:
        new_state = cs.set_autostart(not cs.is_autostart_enabled())
        if self._sources_dialog is not None and self._sources_dialog.winfo_exists():
            self._sources_dialog._refresh_autostart_btn()
        if self._tray is not None:
            try:
                self._tray.update_menu()
            except Exception:
                pass
        return new_state

    def quit_app(self) -> None:
        if self._auto_sync_timer is not None:
            try:
                self.root.after_cancel(self._auto_sync_timer)
            except Exception:
                pass
            self._auto_sync_timer = None
        for tid in self._timers:
            try:
                self.root.after_cancel(tid)
            except Exception:
                pass
        self._timers.clear()
        self._save_geometry()
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    if "--smoke-test" in sys.argv:
        import pystray._win32  # noqa: F401
        if _create_tray_image().size != (64, 64):
            sys.exit(3)
        import tempfile
        with tempfile.TemporaryDirectory() as _tmp:
            _ics = os.path.join(_tmp, "demo.ics")
            cs.ensure_demo_ics(_ics)
            _st = os.path.join(_tmp, "state.json")
            _s = cs.load_state(_st)
            _s["sources"] = [{"id": "d", "name": "Demo", "location": _ics, "enabled": True}]
            cs.save_state(_s, _st)
            _w = CheckinWidgetApp(state_path=_st, base_dir=_tmp, headless_test=True)
            _w.sync_now(background=False)
            if len(_w.items) < 3:
                sys.exit(2)
            _w.quit_app()
        sys.exit(0)
    CheckinWidgetApp().run()
