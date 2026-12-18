"""Desktop UI and application workflow orchestration."""

import os
import queue
import threading
import time
import tkinter as tk
import traceback
from collections import OrderedDict
from tkinter import filedialog, messagebox

import ttkbootstrap as ttk
from ttkbootstrap.constants import BOTH, BOTTOM, CENTER, LEFT, RIGHT, W, X, Y

from .bookshelf import Bookshelf
from .bookshelf_ui import BookshelfUIMixin
from .overlay import OverlayMixin
from .txt import TxtBook
from .web import WebFetcher


class ReaderApp(OverlayMixin, BookshelfUIMixin):
    # 默认配置
    DEFAULT_FONT_FAMILY = "Microsoft YaHei"
    DEFAULT_FONT_SIZE = 10
    DEFAULT_LINE_SPACING = 2
    PREFETCH_PAGES = 2
    PAGE_CACHE_LIMIT = 20
    WHEEL_TURN_COOLDOWN = 0.45
    MIN_WINDOW_SIZE = (700, 400)
    MIN_FISH_SIZE = (240, 160)
    RESIZE_EDGE = 10
    FONT_CHOICES = [
        "Microsoft YaHei", "SimSun", "KaiTi", "SimHei",
        "FangSong", "Consolas", "Courier New", "Arial",
    ]
    # 透明度默认值
    DEFAULT_WINDOW_OPACITY = 100
    DEFAULT_TEXT_OPACITY = 100
    # 分层浮层调试：把真实机器上的 ULW 结果 / 窗口状态写到临时日志，定位真机不显示问题
    DEBUG_LAYERED = os.environ.get("MOYU_DEBUG_LAYERED") == "1"
    _DBG_PATH = os.path.join(os.environ.get("TEMP", "."), "moyu_debug.log")
    # 界面配色：暖灰外壳、白色纸张、低饱和墨绿色主操作
    WINDOW_BG = "#F3F5F6"
    TOOLBAR_BG = "#FFFFFF"
    LIGHT_BG = "#FCFCFB"
    FISH_BG = "#FFFFFF"
    LIGHT_FG = "#263238"
    FISH_FG = "#263238"
    MUTED_FG = "#7B8794"
    BORDER = "#E3E7EA"
    SOFT_HOVER = "#EEF2F3"
    ACCENT = "#2F5D62"
    ACCENT_HOVER = "#244B4F"

    # 字体名到 Windows 字体文件；Pillow 需要具体文件，缺失时回退微软雅黑
    FONT_FILES = {
        "Microsoft YaHei": "msyh.ttc",
        "SimSun": "simsun.ttc",
        "KaiTi": "simkai.ttf",
        "SimHei": "simhei.ttf",
        "FangSong": "simfang.ttf",
        "Consolas": "consola.ttf",
        "Courier New": "cour.ttf",
        "Arial": "arial.ttf",
    }
    FALLBACK_FONT_FILES = (
        "simsunb.ttf", "mingliub.ttc", "simsun.ttc",
        "msyh.ttc", "seguisym.ttf", "segoeui.ttf",
    )
    # 正文排版内边距（px）
    READ_PAD_X = 28
    READ_PAD_TOP = 18
    READ_PAD_BOTTOM = 24

    def __init__(self):
        self.root = ttk.Window(
            title="Moyu Reader · 摸鱼阅读器",
            themename="litera",
            size=(960, 720),
            minsize=self.MIN_WINDOW_SIZE,
        )
        self.root.resizable(True, True)
        self.root.place_window_center()

        # ── 文字浮层窗口 ──
        # 正文用 Pillow 渲成带 alpha 的位图，经 UpdateLayeredWindow 合成到这个
        # 无边框子窗口：背景真透明（阅读区透出主窗背景/桌面），文字清晰（不走
        # colorkey，避免打碎抗锯齿）。字体透明度在合成时用 SourceConstantAlpha
        # 叠加，与主窗 -alpha（窗口透明度）互不干扰。
        self._text_win = tk.Toplevel(self.root)
        self._text_win.overrideredirect(True)
        # WS_EX_LAYERED 与 ULW 都在窗口映射后设置；映射后把浮层绑定为主窗的原生 owned window，
        # 这样 Windows 会原子地最小化、恢复和销毁主窗与正文浮层。
        self._text_win.withdraw()

        # 浮层渲染状态（UpdateLayeredWindow 源位图 + 位置/滚动）
        self._ov_hbm = None              # 源位图 HBITMAP（整章高位图）
        self._ov_hdc = None              # 源位图兼容 DC
        self._ov_dib_ptr = None           # DIB 像素内存地址（复用位图时直接覆盖）
        self._ov_src_w = 0               # 源位图宽
        self._ov_src_h = 0               # 源位图高（内容高，≥ 窗口高）
        self._ov_x = self._ov_y = 0      # 浮层窗口左上角屏幕坐标
        self._ov_w = self._ov_h = 0      # 浮层窗口大小（= 阅读区大小）
        self._scroll = 0                 # 竖向滚动偏移（px）
        self._content = ""               # 当前正文
        self._title = ""                 # 当前章节标题（由浮层渲染，不进主窗）
        self._title_h = 0                # 标题带高度（固定在浮层顶部，不随滚动）
        self._content_h = 0              # 正文排版总高
        self._ov_img = None              # 整章正文高位图（PIL，滚动裁切用）
        self._font_cache = {}            # (family, px_size) -> ImageFont
        self._glyph_font_cache = {}      # (font id, codepoint) -> fallback font / None
        self._font_support_cache = {}    # (font id, codepoint) -> bool
        self._font_missing_cache = {}    # font id -> 缺失字形位图
        self._glyph_width_cache = {}     # (font id, codepoint) -> 字符宽度
        self._web_font_path = None       # 当前网页自带的私有区字体
        self._web_text_font_paths = []   # 与网页字体同设计的正文子集
        self._dbg_blit_count = 0         # 调试：blit 日志计数（限流）
        self._overlay_sync_job = None    # 合并后的布局同步任务
        self._overlay_raise_job = None   # 透明度变化后的层级校正任务
        self._overlay_target = None      # 上一次已同步的浮层目标矩形
        self._ui_queue = queue.Queue()    # 工作线程 → Tk 主线程
        self._native_wheel_queue = queue.Queue()
        self._page_cache = OrderedDict()
        self._page_cache_lock = threading.Lock()
        self._prefetch_inflight = set()
        self._prefetch_events = {}
        self._overlay_wheel_hooks = []
        self._load_generation = 0
        self._closing = False
        if self.DEBUG_LAYERED:
            try:
                open(self._DBG_PATH, "w", encoding="utf-8").close()
            except Exception:
                pass

        # ── 状态变量 ──
        self.current_url = ""
        self.next_url: str | None = None
        self.history: list[str] = []
        self.txt_book: TxtBook | None = None
        self.bookshelf = Bookshelf()
        self.is_web_mode = True
        self._fetching = False
        self._loading_txt = False
        self._transparent_bg = False      # 是否开启背景透明
        self._toolbar_visible = True      # 顶栏是否可见
        self._toolbar_before_fish = True
        self._opacity_before_fish = self.DEFAULT_WINDOW_OPACITY
        self._opacity = 100               # 窗口透明度（%）
        self._text_opacity = 100          # 字体透明度（%），与窗口透明度独立调节
        # 透明度调节面板（单实例）及控件引用
        self._opacity_win = None
        self._bookshelf_win = None
        self._shelf_books = []
        self._scale_win = None
        self._scale_text = None
        self._lbl_win_pct = None
        self._lbl_text_pct = None
        self._drag_x = 0                 # 拖动窗口用
        self._drag_y = 0
        self._last_wheel_turn = 0.0
        self._resize_dir = None
        self._resize_start_geometry = None
        self._resize_start_pointer = None

        # ── tkinter 变量 ──
        self.var_font_family = tk.StringVar(value=self.DEFAULT_FONT_FAMILY)
        self.var_font_size = tk.IntVar(value=self.DEFAULT_FONT_SIZE)
        self.var_line_spacing = tk.IntVar(value=self.DEFAULT_LINE_SPACING)
        self.var_topmost = tk.BooleanVar(value=False)
        self.var_status = tk.StringVar(value="")
        self.var_url = tk.StringVar()
        self.var_page_info = tk.StringVar()
        self.var_page_mode = tk.StringVar(value="auto")

        self._build_ui()
        self._build_context_menu()
        self._bind_keys()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(30, self._poll_ui_queue)

    # ────────────────────────────────────
    #              界面构建
    # ────────────────────────────────────
    def _build_ui(self):
        self._default_bg = self.WINDOW_BG
        self.root.configure(bg=self.WINDOW_BG)

        # 状态栏最先 pack 到底部，避免被正文区域挤出
        self.status_bar = tk.Label(
            self.root, textvariable=self.var_status,
            relief=tk.FLAT, bd=0, anchor=W, padx=24, pady=8,
            font=("Microsoft YaHei", 8), bg=self.WINDOW_BG, fg=self.MUTED_FG,
        )
        self.status_bar.pack(fill=X, side=BOTTOM)

        # 顶部工具栏：白色留白、低饱和主色和轻量描边
        self.toolbar = tk.Frame(
            self.root, bg=self.TOOLBAR_BG, padx=20, pady=14,
            highlightthickness=0,
        )
        self.toolbar.pack(fill=X)

        self.lbl_url = tk.Label(
            self.toolbar, text="MOYU", bg=self.TOOLBAR_BG, fg=self.ACCENT,
            font=("Segoe UI Semibold", 11),
        )
        self.lbl_url.pack(side=LEFT, padx=(0, 18))

        self.entry_url = tk.Entry(
            self.toolbar, textvariable=self.var_url,
            width=20, relief=tk.FLAT, bd=0,
            bg="#F7F8F9", fg=self.LIGHT_FG,
            insertbackground=self.LIGHT_FG,
            selectbackground="#CFE0E1", selectforeground=self.LIGHT_FG,
            highlightthickness=1, highlightbackground=self.BORDER,
            highlightcolor=self.ACCENT, font=("Microsoft YaHei", 10),
        )
        self.entry_url.pack(side=LEFT, fill=X, expand=True, padx=(0, 12), ipady=8)
        self.entry_url.bind("<Return>", lambda e: self._on_fetch())

        self.btn_fetch = tk.Button(
            self.toolbar, text="抓取", command=self._on_fetch,
            width=7, padx=10, pady=8,
            bg=self.ACCENT, fg="#FFFFFF",
            activebackground=self.ACCENT_HOVER, activeforeground="#FFFFFF",
            disabledforeground="#C6D1D2", relief=tk.FLAT, bd=0,
            highlightthickness=0, cursor="hand2", takefocus=0,
            font=("Microsoft YaHei", 9, "bold"),
        )
        self.btn_fetch.pack(side=LEFT)
        self._bind_button_hover(self.btn_fetch, self.ACCENT, self.ACCENT_HOVER)

        self.btn_bookshelf = tk.Button(
            self.toolbar, text="书架", command=self._open_bookshelf,
            width=6, padx=10, pady=8,
            bg=self.TOOLBAR_BG, fg=self.LIGHT_FG,
            activebackground=self.SOFT_HOVER, activeforeground=self.LIGHT_FG,
            disabledforeground="#B6BFC5", relief=tk.FLAT, bd=0,
            highlightthickness=1, highlightbackground=self.BORDER,
            highlightcolor=self.BORDER, cursor="hand2", takefocus=0,
            font=("Microsoft YaHei", 9),
        )
        self.btn_bookshelf.pack(side=LEFT, padx=(10, 0))
        self._bind_button_hover(
            self.btn_bookshelf, self.TOOLBAR_BG, self.SOFT_HOVER,
        )
        self.btn_open = tk.Button(
            self.toolbar, text="打开 TXT", command=self._on_open_txt,
            width=9, padx=10, pady=8,
            bg=self.TOOLBAR_BG, fg=self.LIGHT_FG,
            activebackground=self.SOFT_HOVER, activeforeground=self.LIGHT_FG,
            disabledforeground="#B6BFC5", relief=tk.FLAT, bd=0,
            highlightthickness=1, highlightbackground=self.BORDER,
            highlightcolor=self.BORDER, cursor="hand2", takefocus=0,
            font=("Microsoft YaHei", 9),
        )
        self.btn_open.pack(side=LEFT, padx=(10, 0))
        self._bind_button_hover(self.btn_open, self.TOOLBAR_BG, self.SOFT_HOVER)

        # 保留标题控件以兼容旧逻辑，但不再占用界面高度
        self.lbl_title = tk.Label(
            self.root, text="", font=("Microsoft YaHei", 14, "bold"),
            anchor=CENTER, bg=self.WINDOW_BG, fg=self.LIGHT_FG, pady=0,
        )

        # 阅读区做成一张安静的纸张卡片，正文由透明浮层渲染
        self.text_frame = tk.Frame(
            self.root, bg=self.LIGHT_BG,
            highlightthickness=1, highlightbackground=self.BORDER,
            highlightcolor=self.BORDER,
        )
        self.text_frame.pack(fill=BOTH, expand=True, padx=20, pady=(12, 8))

        self.scrollbar = ttk.Scrollbar(
            self.text_frame, bootstyle="thin", command=self._on_scrollbar,
        )
        self.scrollbar.pack(side=RIGHT, fill=Y, padx=(0, 2), pady=4)

        self._read_area = tk.Frame(self.text_frame, bg=self.LIGHT_BG)
        self._read_area.pack(side=LEFT, fill=BOTH, expand=True)

        self._text_win.bind("<ButtonPress-1>", self._on_text_press)
        self._text_win.bind("<B1-Motion>", self._on_text_motion)
        self._text_win.bind("<ButtonRelease-1>", self._on_text_release)
        self._text_win.bind("<Motion>", self._on_text_hover)
        self._text_win.bind("<Leave>", self._on_text_leave)
        self._text_win.bind("<Expose>", lambda e: self._blit_overlay())
        self._text_win.bind("<Map>", lambda e: self._blit_overlay())

        # 底部翻页栏：隐藏按钮轮廓，只保留清晰的操作文字
        self.nav_bar = tk.Frame(self.root, bg=self.WINDOW_BG, padx=20, pady=8)
        self.nav_bar.pack(fill=X)

        self.btn_prev = tk.Button(
            self.nav_bar, text="上一页", width=8, padx=10, pady=5,
            command=self._on_prev, bg=self.WINDOW_BG, fg=self.MUTED_FG,
            activebackground=self.SOFT_HOVER, activeforeground=self.LIGHT_FG,
            disabledforeground="#B8C0C7", relief=tk.FLAT, bd=0,
            highlightthickness=0, cursor="hand2", takefocus=0,
            font=("Microsoft YaHei", 9),
        )
        self.btn_prev.pack(side=LEFT)
        self._bind_button_hover(self.btn_prev, self.WINDOW_BG, self.SOFT_HOVER)
        self.btn_prev.config(state=tk.DISABLED)

        self.lbl_page_info = tk.Label(
            self.nav_bar, textvariable=self.var_page_info,
            anchor=CENTER, bg=self.WINDOW_BG, fg=self.MUTED_FG,
            font=("Microsoft YaHei", 9),
        )
        self.lbl_page_info.pack(side=LEFT, fill=X, expand=True)

        self.btn_next = tk.Button(
            self.nav_bar, text="下一页", width=8, padx=10, pady=5,
            command=self._on_next, bg=self.WINDOW_BG, fg=self.MUTED_FG,
            activebackground=self.SOFT_HOVER, activeforeground=self.LIGHT_FG,
            disabledforeground="#B8C0C7", relief=tk.FLAT, bd=0,
            highlightthickness=0, cursor="hand2", takefocus=0,
            font=("Microsoft YaHei", 9),
        )
        self.btn_next.pack(side=RIGHT)
        self._bind_button_hover(self.btn_next, self.WINDOW_BG, self.SOFT_HOVER)
        self.btn_next.config(state=tk.DISABLED)
        self._apply_page_mode()

        self._apply_window_opacity()
        self.root.update_idletasks()
        self._text_win.deiconify()
        self._ensure_overlay_owned_by_root()
        self._ensure_overlay_layered()
        self._sync_text_overlay()

    @staticmethod
    def _bind_button_hover(button, normal_bg, hover_bg):
        button.bind(
            "<Enter>",
            lambda _event, b=button, bg=hover_bg: (
                b.configure(bg=bg) if str(b.cget("state")) != tk.DISABLED else None
            ),
        )
        button.bind(
            "<Leave>",
            lambda _event, b=button, bg=normal_bg: b.configure(bg=bg),
        )
    # ────────────────────────────────────
    #           右键菜单（替代设置面板）
    # ────────────────────────────────────
    def _build_context_menu(self):
        menu_options = {
            "tearoff": 0,
            "font": ("Microsoft YaHei", 9),
            "bg": self.TOOLBAR_BG,
            "fg": self.LIGHT_FG,
            "activebackground": self.SOFT_HOVER,
            "activeforeground": self.LIGHT_FG,
            "disabledforeground": "#B6BFC5",
            "selectcolor": self.ACCENT,
            "bd": 0,
            "relief": tk.FLAT,
            "activeborderwidth": 0,
        }
        self.ctx_menu = tk.Menu(self.root, **menu_options)

        font_menu = tk.Menu(self.ctx_menu, **menu_options)
        for f in self.FONT_CHOICES:
            font_menu.add_radiobutton(
                label=f, variable=self.var_font_family, value=f,
                command=self._apply_font,
            )
        self.ctx_menu.add_cascade(label="字体", menu=font_menu)

        size_menu = tk.Menu(self.ctx_menu, **menu_options)
        for s in (4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 18, 20, 24, 28):
            size_menu.add_radiobutton(
                label=f"{s} px", variable=self.var_font_size, value=s,
                command=self._apply_font,
            )
        self.ctx_menu.add_cascade(label="字号", menu=size_menu)

        spacing_menu = tk.Menu(self.ctx_menu, **menu_options)
        for sp in (0, 1, 2, 3, 4, 6, 8, 10, 14, 18):
            spacing_menu.add_radiobutton(
                label=f"{sp} px", variable=self.var_line_spacing, value=sp,
                command=self._apply_font,
            )
        self.ctx_menu.add_cascade(label="行距", menu=spacing_menu)

        page_mode_menu = tk.Menu(self.ctx_menu, **menu_options)
        page_mode_menu.add_radiobutton(
            label="滚动自动翻页", variable=self.var_page_mode, value="auto",
            command=self._apply_page_mode,
        )
        page_mode_menu.add_radiobutton(
            label="手动翻页", variable=self.var_page_mode, value="manual",
            command=self._apply_page_mode,
        )
        self.ctx_menu.add_cascade(label="翻页方式", menu=page_mode_menu)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(
            label="透明度调节…", command=self._open_opacity_dialog,
        )
        self._fish_menu_index = self.ctx_menu.index("end") + 1
        self.ctx_menu.add_command(
            label="摸鱼模式", command=self._toggle_transparent_bg,
        )
        self.ctx_menu.add_command(label="书架", command=self._open_bookshelf)
        self.ctx_menu.add_checkbutton(
            label="窗口置顶", variable=self.var_topmost,
            command=self._on_topmost_changed,
        )

        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(
            label="显示 / 隐藏工具栏", command=self._toggle_toolbar,
        )
        self.ctx_menu.add_command(
            label="老板键（Esc）", command=self._on_boss_key,
        )

        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="上一页", command=self._on_prev)
        self.ctx_menu.add_command(label="下一页", command=self._on_next)

    def _update_fish_menu_label(self):
        label = "✓ 摸鱼模式" if self._transparent_bg else "摸鱼模式"
        self.ctx_menu.entryconfig(self._fish_menu_index, label=label)

    def _show_context_menu(self, event):
        self._update_fish_menu_label()
        self.ctx_menu.post(event.x_root, event.y_root)

    def _show_context_menu_center(self, _event=None):
        self._update_fish_menu_label()
        x = self.root.winfo_rootx() + self.root.winfo_width() // 2
        y = self.root.winfo_rooty() + self.root.winfo_height() // 2
        self.ctx_menu.post(x, y)
    # ────────────────────────────────────
    #              快捷键
    # ────────────────────────────────────
    def _bind_keys(self):
        # 正文浮层是独立 Toplevel，不继承主窗的键盘绑定；两个窗口都要绑定，
        # 否则用户点过正文/拖动后 Esc 老板键和翻页键会失效。
        for target in (self.root, self._text_win):
            target.bind("<Escape>", lambda e: self._on_boss_key())
            target.bind("<Left>", self._on_prev_key)
            target.bind("<Right>", self._on_next_key)
            target.bind("<Control-o>", lambda e: self._on_open_txt())
            target.bind("<Control-b>", self._on_bookshelf_key)
            target.bind("<Up>", self._on_scroll_up_key)
            target.bind("<Down>", self._on_scroll_down_key)
            target.bind("<Prior>", self._on_page_up_key)
            target.bind("<Next>", self._on_page_down_key)
            target.bind("<Button-3>", self._show_context_menu)
            target.bind("<F2>", self._show_context_menu_center)

        # Windows 的鼠标滚轮事件会发给焦点窗口，而不是始终发给鼠标下的窗口。
        # 使用 bind_all 覆盖主窗、正文浮层、输入框和按钮，避免焦点变化后滚轮失效。
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)

        # 右键菜单（鼠标 + 键盘 F2）
        # 窗口透明度为 0 时主窗不可见，浮层仍是阅读区唯一可交互的顶层。

        # 文字浮层同步：主窗口移动/缩放、阅读区布局变化时重新对齐。
        # Configure 事件会连续成批到达，统一合并到 after_idle，且 _sync_text_overlay
        # 内部绝不能再调用 update/update_idletasks，否则会重入事件泵并形成死循环。
        self.root.bind("<Configure>", self._schedule_overlay_sync)
        self._read_area.bind("<Configure>", self._schedule_overlay_sync)
        self.text_frame.bind("<Configure>", self._schedule_overlay_sync)
        # 主窗被激活/点击时重新确认 owned 浮层与工具面板的原生层级
        self.root.bind("<FocusIn>", self._raise_reader_layers)
        self.root.bind("<Activate>", self._raise_reader_layers)
        self.root.bind("<Button-1>", self._on_root_click)
        # 从最小化恢复（老板键/任务栏）：重新显示并对齐文字浮层
        self.root.bind("<Map>", self._on_window_restored)
        self.root.bind("<Visibility>", self._on_window_restored, add="+")
        # 正文窗口是主窗的 owned window，会随主窗一起隐藏和恢复。

    def _on_mousewheel(self, event):
        if not event.delta:
            return
        steps = max(1, abs(int(event.delta / 120)))
        self._scroll_or_turn((-steps if event.delta > 0 else steps) * 3)
        return "break"

    def _scroll_or_turn(self, lines):
        """正文内正常滚动；到达顶部/底部后，继续滚轮则翻页。"""
        before = self._scroll
        self._scroll_by(lines)
        if self._scroll != before:
            return
        if self.var_page_mode.get() != "auto":
            return
        if self._fetching or self._loading_txt:
            return
        now = time.monotonic()
        if now - self._last_wheel_turn < self.WHEEL_TURN_COOLDOWN:
            return
        self._last_wheel_turn = now
        if lines > 0:
            self._on_next()
        elif lines < 0:
            self._on_prev()

    def _text_entry_has_focus(self):
        focused = self.root.focus_get()
        return isinstance(focused, (tk.Entry, ttk.Entry))

    def _on_prev_key(self, _event=None):
        if self._text_entry_has_focus():
            return None
        self._on_prev()
        return "break"

    def _on_next_key(self, _event=None):
        if self._text_entry_has_focus():
            return None
        self._on_next()
        return "break"

    def _on_scroll_up_key(self, _event=None):
        if self._text_entry_has_focus():
            return None
        self._scroll_by(-3)
        return "break"

    def _on_scroll_down_key(self, _event=None):
        if self._text_entry_has_focus():
            return None
        self._scroll_by(3)
        return "break"

    def _on_page_up_key(self, _event=None):
        if self._text_entry_has_focus():
            return None
        page_lines = max(1, self._ov_h // max(1, self._line_h()) - 1)
        self._scroll_by(-page_lines)
        return "break"

    def _on_page_down_key(self, _event=None):
        if self._text_entry_has_focus():
            return None
        page_lines = max(1, self._ov_h // max(1, self._line_h()) - 1)
        self._scroll_by(page_lines)
        return "break"

    def _on_root_click(self, event=None):
        # 主窗的 Button-1 绑定也会收到子控件事件。只处理真正的空白阅读区，
        # 不能把网址输入框、按钮等控件的焦点抢回主窗。
        if event is not None and event.widget not in (
                self.root, self._read_area, self.text_frame, self.lbl_title):
            return
        self._raise_reader_layers()
        self.root.focus_set()

    # ────────────────────────────────────
    #            背景透明 & 外观
    # ────────────────────────────────────
    def _toggle_transparent_bg(self):
        """切换摸鱼模式：去标题栏 + 背景淡出 + 极简布局"""
        self._transparent_bg = not self._transparent_bg
        if self._transparent_bg:
            # ── 开启摸鱼 ──
            self._opacity_before_fish = self._opacity
            self._toolbar_before_fish = self._toolbar_visible
            self.root.minsize(*self.MIN_FISH_SIZE)
            self._detach_overlay_owner()
            self.root.overrideredirect(True)           # 去标题栏
            self._ensure_overlay_owned_by_root()
            self.root.after_idle(self._ensure_overlay_owned_by_root)
            self._opacity = 35                         # 摸鱼模式默认 35%
            self._apply_topmost()                      # 主窗与浮层一起置顶
            # 白色基准 + 整窗 alpha 淡出（真透明，桌面透出）
            self._apply_window_opacity()
            self._apply_text_opacity()                 # 按白色背景基准重渲正文
            # 隐藏多余控件
            self.scrollbar.pack_forget()
            self.toolbar.pack_forget()
            self.lbl_title.pack_forget()
            self.nav_bar.pack_forget()
            self.status_bar.pack_forget()
            self._toolbar_visible = False
        else:
            # ── 关闭摸鱼 ──
            self._detach_overlay_owner()
            self.root.overrideredirect(False)
            self._ensure_overlay_owned_by_root()
            self.root.after_idle(self._ensure_overlay_owned_by_root)
            self.root.minsize(*self.MIN_WINDOW_SIZE)
            self._opacity = self._opacity_before_fish
            self._apply_topmost()
            # 恢复配色（亮色基准 + 当前窗口透明度）
            self._apply_window_opacity()
            self._apply_text_opacity()
            self.status_bar.config(fg=self.MUTED_FG)
            self._rebuild_layout()
            self._toolbar_visible = self._toolbar_before_fish
            if not self._toolbar_visible:
                self.toolbar.pack_forget()

    # ── 拖动窗口（无标题栏时） ──
    def _resize_direction_at(self, x, y):
        """摸鱼模式没有系统边框，自行识别边缘/四角作为连续缩放手柄。"""
        if not self._transparent_bg:
            return None
        w, h = max(1, self._ov_w), max(1, self._ov_h)
        edge = min(self.RESIZE_EDGE, max(4, min(w, h) // 5))
        if x < 0 or y < 0 or x > w or y > h:
            return None
        left = x <= edge
        right = x >= w - edge
        top = y <= edge
        bottom = y >= h - edge
        if top and left:
            return "nw"
        if top and right:
            return "ne"
        if bottom and left:
            return "sw"
        if bottom and right:
            return "se"
        if left:
            return "w"
        if right:
            return "e"
        if top:
            return "n"
        if bottom:
            return "s"
        return None

    def _on_text_press(self, event):
        direction = self._resize_direction_at(event.x, event.y)
        if direction:
            self._resize_dir = direction
            self._resize_start_pointer = (event.x_root, event.y_root)
            self._resize_start_geometry = (
                self.root.winfo_x(), self.root.winfo_y(),
                self.root.winfo_width(), self.root.winfo_height(),
            )
            self.root.focus_set()
            return "break"
        self._on_drag_start(event)

    def _on_text_motion(self, event):
        if self._resize_dir:
            self._resize_from_pointer(event.x_root, event.y_root)
            return "break"
        self._on_drag_motion(event)

    def _on_text_release(self, _event=None):
        if self._resize_dir:
            self._resize_dir = None
            self._resize_start_pointer = None
            self._resize_start_geometry = None
            self._text_win.config(cursor="arrow")
            return "break"

    def _resize_from_pointer(self, x_root, y_root):
        if not self._resize_dir or not self._resize_start_geometry:
            return
        start_x, start_y, start_w, start_h = self._resize_start_geometry
        start_px, start_py = self._resize_start_pointer
        dx, dy = x_root - start_px, y_root - start_py
        min_w, min_h = self.MIN_FISH_SIZE

        width, height = start_w, start_h
        x, y = start_x, start_y
        if "e" in self._resize_dir:
            width = max(min_w, start_w + dx)
        if "s" in self._resize_dir:
            height = max(min_h, start_h + dy)
        if "w" in self._resize_dir:
            width = max(min_w, start_w - dx)
            x = start_x + start_w - width
        if "n" in self._resize_dir:
            height = max(min_h, start_h - dy)
            y = start_y + start_h - height
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _on_text_hover(self, event):
        if self._resize_dir:
            return
        direction = self._resize_direction_at(event.x, event.y)
        cursor = {
            "n": "size_ns", "s": "size_ns",
            "e": "size_we", "w": "size_we",
            "ne": "size_ne_sw", "sw": "size_ne_sw",
            "nw": "size_nw_se", "se": "size_nw_se",
        }.get(direction, "arrow")
        try:
            self._text_win.config(cursor=cursor)
        except tk.TclError:
            self._text_win.config(cursor="arrow")

    def _on_text_leave(self, _event=None):
        if not self._resize_dir:
            self._text_win.config(cursor="arrow")

    def _on_drag_start(self, event):
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()
        self._text_win.focus_set()

    def _on_drag_motion(self, event):
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _rebuild_layout(self):
        """将所有控件按正确顺序重新 pack。"""
        for w in (self.toolbar, self.lbl_title, self.text_frame,
                  self.nav_bar, self.status_bar):
            w.pack_forget()
        self.status_bar.pack(fill=X, side=BOTTOM)
        self.toolbar.pack(fill=X)
        self.text_frame.pack(fill=BOTH, expand=True, padx=20, pady=(12, 8))
        self.nav_bar.pack(fill=X)
        self._apply_page_mode()
        self.scrollbar.pack(side=RIGHT, fill=Y, padx=(0, 2), pady=4)
        self._read_area.pack(side=LEFT, fill=BOTH, expand=True)
        self._schedule_overlay_sync()


    # ────────────────────────────────────
    #       透明度调节面板（0-100% 无极）
    # ────────────────────────────────────


    def _open_opacity_dialog(self):
        """打开透明度调节面板：窗口和字体两条独立滑块。"""
        self._close_bookshelf_window()
        if self._opacity_win is not None and self._opacity_win.winfo_exists():
            self._raise_reader_panel()
            self._opacity_win.focus_set()
            return

        win = tk.Toplevel(self.root)
        win.withdraw()
        win.title("透明度调节")
        win.transient(self.root)
        win.resizable(False, False)
        win.configure(bg=self.TOOLBAR_BG)
        if self._transparent_bg or self.var_topmost.get():
            win.attributes("-topmost", True)
        self._opacity_win = win

        label_font = ("Microsoft YaHei", 9)
        label_options = {
            "bg": self.TOOLBAR_BG,
            "fg": self.MUTED_FG,
            "font": label_font,
        }

        tk.Label(win, text="窗口透明度", **label_options).grid(
            row=0, column=0, padx=(18, 8), pady=(18, 8), sticky="w")
        self._lbl_win_pct = tk.Label(
            win, text=f"{self._opacity:.0f}%", bg=self.TOOLBAR_BG,
            fg=self.LIGHT_FG, font=label_font, width=5, anchor="e")
        self._lbl_win_pct.grid(row=0, column=2, padx=(8, 18), pady=(18, 8))
        self._scale_win = ttk.Scale(
            win, from_=0, to=100, length=220, value=self._opacity,
            command=lambda v: self._on_opacity_scale("win", v),
        )
        self._scale_win.grid(row=0, column=1, padx=4, pady=(18, 8))

        tk.Label(win, text="文字透明度", **label_options).grid(
            row=1, column=0, padx=(18, 8), pady=8, sticky="w")
        self._lbl_text_pct = tk.Label(
            win, text=f"{self._text_opacity:.0f}%", bg=self.TOOLBAR_BG,
            fg=self.LIGHT_FG, font=label_font, width=5, anchor="e")
        self._lbl_text_pct.grid(row=1, column=2, padx=(8, 18), pady=8)
        self._scale_text = ttk.Scale(
            win, from_=0, to=100, length=220, value=self._text_opacity,
            command=lambda v: self._on_opacity_scale("text", v),
        )
        self._scale_text.grid(row=1, column=1, padx=4, pady=8)

        btns = tk.Frame(win, bg=self.TOOLBAR_BG)
        btns.grid(row=2, column=0, columnspan=3, pady=(12, 8))
        reset_button = tk.Button(
            btns, text="恢复默认", width=10, padx=10, pady=6,
            command=self._reset_opacity, bg=self.TOOLBAR_BG,
            fg=self.LIGHT_FG, activebackground=self.SOFT_HOVER,
            activeforeground=self.LIGHT_FG, relief=tk.FLAT, bd=0,
            highlightthickness=1, highlightbackground=self.BORDER,
            cursor="hand2", takefocus=0, font=label_font,
        )
        reset_button.pack(side=LEFT, padx=5)
        self._bind_button_hover(reset_button, self.TOOLBAR_BG, self.SOFT_HOVER)

        close_button = tk.Button(
            btns, text="完成", width=10, padx=10, pady=6,
            command=self._close_opacity_window, bg=self.ACCENT, fg="#FFFFFF",
            activebackground=self.ACCENT_HOVER, activeforeground="#FFFFFF",
            relief=tk.FLAT, bd=0, highlightthickness=0,
            cursor="hand2", takefocus=0, font=("Microsoft YaHei", 9, "bold"),
        )
        close_button.pack(side=LEFT, padx=5)
        self._bind_button_hover(close_button, self.ACCENT, self.ACCENT_HOVER)


        self._present_dialog(win)

    def _close_opacity_window(self):
        win = self._opacity_win
        self._opacity_win = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

    def _present_dialog(self, win, size=None):
        """将工具窗口精确居中，并维持其位于正文浮层之上。"""
        win.bind("<FocusIn>", lambda _event: self._raise_reader_panel(), add="+")
        win.update_idletasks()
        width = win.winfo_reqwidth()
        height = win.winfo_reqheight()
        if size is not None:
            width = max(width, int(size[0]))
            height = max(height, int(size[1]))
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
        x = max(0, min(x, win.winfo_screenwidth() - width))
        y = max(0, min(y, win.winfo_screenheight() - height))

        win.geometry(f"{width}x{height}+{x}+{y}")
        win.deiconify()
        win.update_idletasks()

        # 系统标题栏和边框会改变外层窗口尺寸，映射后再按真实客户区校正一次。
        root_center_x = self.root.winfo_rootx() + self.root.winfo_width() // 2
        root_center_y = self.root.winfo_rooty() + self.root.winfo_height() // 2
        dialog_center_x = win.winfo_rootx() + win.winfo_width() // 2
        dialog_center_y = win.winfo_rooty() + win.winfo_height() // 2
        x += root_center_x - dialog_center_x
        y += root_center_y - dialog_center_y
        x = max(0, min(x, win.winfo_screenwidth() - width))
        y = max(0, min(y, win.winfo_screenheight() - height))
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.update_idletasks()
        self._raise_reader_layers()
        win.focus_set()
    def _on_opacity_scale(self, which: str, value):
        """滑块拖动回调：实时应用 + 更新百分比标签"""
        v = float(value)
        if which == "win":
            self._set_opacity(v)
            if self._lbl_win_pct is not None:
                self._lbl_win_pct.config(text=f"{v:.0f}%")
        else:
            self._set_text_opacity(v)
            if self._lbl_text_pct is not None:
                self._lbl_text_pct.config(text=f"{v:.0f}%")

    def _sync_opacity_ui(self):
        """把当前状态同步回面板控件（恢复默认 / 重开面板时用）。
        面板可能已关闭，需逐个检查控件是否仍存在，避免 TclError。"""
        if self._scale_win is not None and self._scale_win.winfo_exists():
            self._scale_win.set(self._opacity)
        if self._scale_text is not None and self._scale_text.winfo_exists():
            self._scale_text.set(self._text_opacity)
        if self._lbl_win_pct is not None and self._lbl_win_pct.winfo_exists():
            self._lbl_win_pct.config(text=f"{self._opacity:.0f}%")
        if self._lbl_text_pct is not None and self._lbl_text_pct.winfo_exists():
            self._lbl_text_pct.config(text=f"{self._text_opacity:.0f}%")

    def _reset_opacity(self):
        """恢复默认透明度（窗口/字体均 100%）"""
        self._set_opacity(self.DEFAULT_WINDOW_OPACITY)
        self._set_text_opacity(self.DEFAULT_TEXT_OPACITY)
        self._sync_opacity_ui()

    def _on_topmost_changed(self):
        self._apply_topmost()

    def _apply_topmost(self):
        """摸鱼模式强制置顶；普通模式跟随菜单勾选。主窗与正文浮层必须同步。"""
        enabled = self._transparent_bg or self.var_topmost.get()
        self.root.attributes("-topmost", enabled)
        self._text_win.attributes("-topmost", enabled)
        for attribute in ("_bookshelf_win", "_opacity_win"):
            panel = getattr(self, attribute, None)
            if panel is None:
                continue
            try:
                if panel.winfo_exists():
                    panel.attributes("-topmost", enabled)
            except tk.TclError:
                pass
        if enabled:
            self._raise_reader_layers()

    def _apply_page_mode(self, _event=None):
        """自动滚动模式隐藏翻页按钮；手动模式才显示。"""
        manual = (
            self.var_page_mode.get() == "manual"
            and not self._transparent_bg
        )
        for widget in (self.btn_prev, self.lbl_page_info, self.btn_next):
            widget.pack_forget()
        if manual:
            self.btn_prev.pack(side=LEFT)
        self.lbl_page_info.pack(side=LEFT, fill=X, expand=True)
        if manual:
            self.btn_next.pack(side=RIGHT)
    def _toggle_toolbar(self):
        """显示/隐藏顶部工具栏"""
        if self._transparent_bg:
            return
        if self._toolbar_visible:
            self.toolbar.pack_forget()
            self._toolbar_visible = False
        else:
            # 重新 pack 到最顶部
            self.toolbar.pack(fill=X, before=self.text_frame)
            self._toolbar_visible = True

    def _on_boss_key(self):
        if self._transparent_bg:
            # 摸鱼模式下 overrideredirect(True) 导致 iconify() 在 Windows 上无效
            # 先临时关闭 overrideredirect 再最小化，恢复时重新启用。
            self._detach_overlay_owner()
            self.root.overrideredirect(False)
            self.root.update_idletasks()
            self._ensure_overlay_owned_by_root()
            self._ensure_overlay_layered()
        # 正文窗口是主窗的 owned window，Windows 会随主窗一起隐藏。
        self.root.iconify()

    def _on_window_restored(self, event=None):
        """主窗恢复后，恢复主窗模式并重新同步其 owned 正文窗口。"""
        if self._closing or (event is not None and event.widget != self.root):
            return
        if self._transparent_bg and not self.root.overrideredirect():
            self._detach_overlay_owner()
            self.root.overrideredirect(True)
            self.root.attributes("-alpha", self._opacity / 100.0)
            self._apply_topmost()
        self._ensure_overlay_owned_by_root()
        # owned ULW 窗口随主窗隐藏后表面会被清空；恢复事件内立即重绘，
        # 不依赖定时器，也不会让文字先于主窗出现。
        self._overlay_target = None
        self._schedule_overlay_sync()
    # ────────────────────────────────────
    #              字体应用
    # ────────────────────────────────────
    def _apply_font(self, *_args):
        self._font_cache.clear()
        self._glyph_font_cache.clear()
        self._font_support_cache.clear()
        self._font_missing_cache.clear()
        self._glyph_width_cache.clear()
        self._render_overlay()
        self._blit_overlay()

    # ────────────────────────────────────
    #             内容展示
    # ────────────────────────────────────
    def _display(self, title: str, content: str):
        # 标题作为小说内容的一部分，由浮层渲染（清晰、不随窗口透明度淡出），
        # 主窗里不再显示（避免同一标题出现两份、行为不一致）
        self._title = title
        try:
            self.lbl_title.config(text="")
        except Exception:
            pass
        self._content = content
        self._scroll = 0
        self._render_overlay()
        self._blit_overlay()
        self._dbg_dump_overlay("display")

    def _post_ui(self, callback):
        """工作线程只能投递回调；任何 Tk 调用都留给主线程执行。"""
        if not self._closing:
            self._ui_queue.put(callback)

    def _poll_ui_queue(self):
        """在主线程消费工作线程结果，避免跨线程操作 Tk。"""
        if self._closing:
            return
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                traceback.print_exc()
        self._drain_native_wheel_events()
        try:
            self.root.after(40, self._poll_ui_queue)
        except tk.TclError:
            pass

    def _drain_native_wheel_events(self):
        """消费浮层 Win32 钩子转来的滚轮增量。"""
        total = 0
        while True:
            try:
                total += self._native_wheel_queue.get_nowait()
            except queue.Empty:
                break
        if not total:
            return
        steps = max(1, abs(total) // 120)
        self._scroll_or_turn((-steps if total > 0 else steps) * 3)

    def _cache_get_page(self, url: str):
        with self._page_cache_lock:
            result = self._page_cache.get(url)
            if result is not None:
                self._page_cache.move_to_end(url)
            return result

    def _cache_put_page(self, url: str, result: dict):
        with self._page_cache_lock:
            self._page_cache[url] = result
            self._page_cache.move_to_end(url)
            while len(self._page_cache) > self.PAGE_CACHE_LIMIT:
                self._page_cache.popitem(last=False)

    def _schedule_prefetch(self, start_url: str | None, count: int | None = None):
        """后台顺序预取后续页面，不触碰 Tk 控件。"""
        if not start_url or self._closing:
            return
        count = self.PREFETCH_PAGES if count is None else max(0, int(count))
        if count <= 0:
            return
        threading.Thread(
            target=self._prefetch_worker,
            args=(start_url, count),
            daemon=True,
        ).start()

    def _schedule_prefetch_after_display(
            self, source_url: str, next_url: str | None, generation: int):
        """当前页先进入 Tk 事件循环完成显示，再启动后台预取。"""
        if not next_url or self._closing:
            return

        def start():
            if (self._closing
                    or generation != self._load_generation
                    or self.current_url != source_url):
                return
            self._schedule_prefetch(next_url)

        try:
            self.root.after(180, start)
        except tk.TclError:
            pass

    def _prefetch_worker(self, current_url: str, count: int):
        for _ in range(count):
            if self._closing or not current_url:
                return
            cached = self._cache_get_page(current_url)
            if cached is not None:
                current_url = cached.get("next_url")
                continue

            fetch_url = current_url
            with self._page_cache_lock:
                event = self._prefetch_events.get(fetch_url)
                owns_fetch = event is None
                if owns_fetch:
                    event = threading.Event()
                    self._prefetch_inflight.add(fetch_url)
                    self._prefetch_events[fetch_url] = event
            if not owns_fetch:
                event.wait(timeout=30)
                cached = self._cache_get_page(fetch_url)
                if cached is not None:
                    current_url = cached.get("next_url")
                    continue
                return

            try:
                result = WebFetcher.fetch(fetch_url)
                if self._closing:
                    return
                self._cache_put_page(fetch_url, result)
                current_url = result.get("next_url")
            except Exception:
                return
            finally:
                with self._page_cache_lock:
                    self._prefetch_inflight.discard(fetch_url)
                    event = self._prefetch_events.pop(fetch_url, None)
                    if event is not None:
                        event.set()

    # ────────────────────────────────────
    #             网页抓取
    # ────────────────────────────────────
    def _on_fetch(self):
        url = self.var_url.get().strip()
        if not url:
            self.entry_url.focus_set()
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
            self.var_url.set(url)
        if self._fetching:
            return

        # 新的网页加载会让尚未完成的 TXT 加载失效。
        self._loading_txt = False
        self.btn_open.config(state=tk.NORMAL)
        self._load_generation += 1
        generation = self._load_generation
        cached = self._cache_get_page(url)
        if cached is not None:
            self._fetching = False
            self.btn_fetch.config(state=tk.NORMAL)
            self._on_fetch_done(url, cached, generation)
            return

        self._fetching = True
        self.btn_fetch.config(state=tk.DISABLED)
        self.var_status.set("正在抓取…")

        def _do():
            try:
                result = WebFetcher.fetch(url)
                self._post_ui(
                    lambda result=result: self._on_fetch_done(url, result, generation)
                )
            except Exception as err:
                msg = str(err)
                self._post_ui(
                    lambda msg=msg: self._on_fetch_error(msg, generation)
                )

        threading.Thread(target=_do, daemon=True).start()

    def _on_fetch_done(
            self, url: str, result: dict, generation: int):
        if generation != self._load_generation:
            return
        self._fetching = False
        self.btn_fetch.config(state=tk.NORMAL)

        if not self.is_web_mode:
            # 从 TXT 切换到网页成功后再丢弃本地书；抓取失败时可继续阅读原 TXT。
            self.history.clear()
        self.is_web_mode = True
        self.txt_book = None
        self._set_web_font(
            result.get("font_path"),
            result.get("text_font_paths"),
        )
        self.current_url = url
        self.next_url = result.get("next_url")

        # 网页抓取结果全部作为可滚动正文处理，不保留固定标题带。
        title = (result.get("title") or "").strip()
        content = result.get("content") or ""
        if title and not content.lstrip().startswith(title):
            content = f"{title}\n\n{content}" if content else title
        self._display("", content)
        self._cache_put_page(url, result)

        self.btn_prev.config(state=tk.NORMAL if self.history else tk.DISABLED)
        self.btn_next.config(state=tk.NORMAL if self.next_url else tk.DISABLED)
        self.var_page_info.set("")
        self.var_status.set("")
        self._schedule_prefetch_after_display(url, self.next_url, generation)

    def _on_fetch_error(self, msg: str, generation: int):
        if generation != self._load_generation:
            return
        self._fetching = False
        self.btn_fetch.config(state=tk.NORMAL)
        self.var_status.set("")
        messagebox.showerror("抓取失败", f"无法获取页面内容：\n{msg}")

    # ────────────────────────────────────
    #             TXT 文件
    # ────────────────────────────────────
    def _on_open_txt(self):
        if self._loading_txt:
            return
        filepath = filedialog.askopenfilename(
            title="打开小说文件",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not filepath:
            return
        saved = self.bookshelf.get(filepath)
        resume_index = saved.chapter_index if saved is not None else None
        self._load_txt_path(filepath, resume_index=resume_index)

    def _load_txt_path(self, filepath: str, resume_index: int | None = None):
        if self._loading_txt:
            return

        # 文件读取和编码检测可能耗时；取消上一轮网页加载并放到后台线程。
        self._load_generation += 1
        generation = self._load_generation
        self._fetching = False
        self._loading_txt = True
        self.btn_fetch.config(state=tk.NORMAL)
        self.btn_open.config(state=tk.DISABLED)
        self.var_status.set("正在读取…")

        def _load():
            try:
                book = TxtBook(filepath)
                self._post_ui(
                    lambda: self._on_txt_loaded(
                        filepath, book, generation, resume_index,
                    )
                )
            except Exception as err:
                msg = str(err)
                self._post_ui(
                    lambda msg=msg: self._on_txt_error(msg, generation)
                )

        threading.Thread(target=_load, daemon=True).start()
    def _on_txt_loaded(
            self, filepath: str, book: TxtBook, generation: int,
            resume_index: int | None = None):
        if generation != self._load_generation:
            return
        self._loading_txt = False
        self.btn_open.config(state=tk.NORMAL)
        self._set_web_font(None, [])
        if resume_index is not None:
            book.go_to(resume_index)
        shelf_error = None
        try:
            self.bookshelf.add(filepath)
        except OSError as err:
            shelf_error = err
        self.txt_book = book
        self.is_web_mode = False
        self.next_url = None
        self.history.clear()
        self._show_txt_page()
        self.var_status.set("")
        if shelf_error is not None:
            messagebox.showerror("书架", f"无法保存书架数据：\n{shelf_error}")


    def _on_txt_error(self, msg: str, generation: int):
        if generation != self._load_generation:
            return
        self._loading_txt = False
        self.btn_open.config(state=tk.NORMAL)
        self.var_status.set("")
        messagebox.showerror("打开失败", f"无法读取文件：\n{msg}")

    def _show_txt_page(self):
        if not self.txt_book:
            return
        title, content = self.txt_book.current()
        self._display(title, content)
        self.btn_prev.config(state=tk.NORMAL if self.txt_book.has_prev() else tk.DISABLED)
        self.btn_next.config(state=tk.NORMAL if self.txt_book.has_next() else tk.DISABLED)
        self.var_page_info.set(f"{self.txt_book.current_index + 1} / {self.txt_book.total}")
        try:
            self.bookshelf.update_progress(
                self.txt_book.filepath,
                self.txt_book.current_index,
                self.txt_book.total,
            )
        except OSError:
            pass

    # ────────────────────────────────────
    #               翻页
    # ────────────────────────────────────
    def _on_prev(self):
        if self._fetching or self._loading_txt:
            return
        if not self.is_web_mode and self.txt_book:
            self.txt_book.go_prev()
            self._show_txt_page()
        elif self.is_web_mode and self.history:
            url = self.history.pop()
            self.var_url.set(url)
            self._on_fetch()

    def _on_next(self):
        if self._fetching or self._loading_txt:
            return
        if not self.is_web_mode and self.txt_book:
            self.txt_book.go_next()
            self._show_txt_page()
        elif self.is_web_mode and self.next_url:
            self.history.append(self.current_url)
            self.var_url.set(self.next_url)
            self._on_fetch()

    # ────────────────────────────────────
    #               启动
    # ────────────────────────────────────
    def run(self):
        self.root.mainloop()


    def _on_close(self):
        if self._closing:
            return
        self._closing = True
        with self._page_cache_lock:
            for event in self._prefetch_events.values():
                event.set()
            self._prefetch_events.clear()
            self._prefetch_inflight.clear()
        if self._overlay_sync_job is not None:
            try:
                self.root.after_cancel(self._overlay_sync_job)
            except tk.TclError:
                pass
            self._overlay_sync_job = None
        if self._overlay_raise_job is not None:
            try:
                self.root.after_cancel(self._overlay_raise_job)
            except tk.TclError:
                pass
            self._overlay_raise_job = None
        self._cleanup_overlay()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

