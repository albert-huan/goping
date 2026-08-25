"""
GoPing - 一个简单的 Ping 图形界面工具（中文界面，现代视觉风格）。

依赖安装:
    pip install -r requirements.txt

运行:
    python goping.py
"""

# 关闭 tkinter 动态创建实例变量的类型检查误报
# pyright: reportUninitializedInstanceVariable=false, reportMissingTypeArgument=false, reportAttributeAccessIssue=false, reportCallIssue=false

import os
import platform
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import messagebox, ttk

# ---------- 缩放（适配高 DPI / 系统缩放）----------
# 以 96 DPI 为基准，按系统显示缩放比例放大固定尺寸（窗口、高度、字号等）。
def _detect_dpi_scale() -> float:
    try:
        import ctypes
        # 让程序感知系统 DPI，避免被 OS 整体拉伸导致模糊
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_SYSTEM_DPI_AWARE
        except Exception:
            pass
        try:
            raw_dpi = ctypes.windll.gdi32.GetDeviceCaps(ctypes.windll.user32.GetDC(0), 88)  # LOGPIXELSX=88
            return max(1.0, raw_dpi / 96.0)
        except Exception:
            return 1.0
    except Exception:
        return 1.0


DPI_SCALE = _detect_dpi_scale()

import matplotlib
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei UI", "SimHei", "Arial Unicode MS"]
matplotlib.rcParams["axes.unicode_minus"] = False

# ---------- 常量 ----------
DEFAULT_HOST = "127.0.0.1"
DEFAULT_SIZE = 32
DEFAULT_INTERVAL = 100
DEFAULT_TIMEOUT = 500
DEFAULT_COUNT = 10  # 0 表示持续 ping
MAX_GRAPH_POINTS = 200
GRAPH_WINDOW = 50  # 图表固定视口大小（点数）
MAX_LOG_LINES = 500

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_PATH = os.path.join(APP_DIR, "app_icon.ico")

# ---------- 主题配色 ----------
COLOR_BG = "#eef2f7"            # 窗口背景
COLOR_CARD = "#ffffff"          # 卡片背景
COLOR_HEADER = "#1e3a5f"        # 标题栏深蓝
COLOR_TEXT = "#1f2937"          # 主文字
COLOR_MUTED = "#6b7280"         # 次要文字
COLOR_BORDER = "#d7dee8"        # 边框
COLOR_ACCENT = "#2563eb"        # 强调蓝
COLOR_ACCENT_HOVER = "#1d4ed8"
COLOR_OK = "#16a34a"            # 成功/运行中
COLOR_OK_HOVER = "#15803d"
COLOR_DANGER = "#dc2626"        # 停止/错误
COLOR_DANGER_HOVER = "#b91c1c"
COLOR_CHART_BG = "#f6f9ff"      # 图表背景
COLOR_CHART_GRID = "#d7dee8"
FONT_FAMILY = "Microsoft YaHei UI"
FONT_MONO = "Consolas"

# 状态徽章样式
BADGE_STYLES = {
    "idle": ("● 就绪", "#4b5f77"),
    "running": ("● 运行中", COLOR_OK),
    "stopped": ("● 已停止", "#4b5f77"),
    "failed": ("● 失败", COLOR_DANGER),
}

# 当前运行平台（用于构造 ping 命令与解码编码）
IS_WINDOWS = os.name == "nt"
IS_MAC = platform.system() == "Darwin"

# 解析工具函数：为不同平台构建 ping 命令
def _build_ping_cmd(host: str, size: int, timeout_ms: int) -> list:
    if IS_WINDOWS:
        return ["ping", "-n", "1", "-l", str(size), "-w", str(timeout_ms), host]
    if IS_MAC:
        # macOS: -c 次数, -s 包大小(bytes), -W 超时(毫秒)
        return ["ping", "-c", "1", "-s", str(size), "-W", str(timeout_ms), host]
    # Linux/其它: -c 次数, -s 包大小, -W 超时(秒)。
    # 保留小数，避免 1,500 ms 被截断成 1 秒。
    timeout_seconds = f"{timeout_ms / 1000.0:g}"
    return ["ping", "-c", "1", "-s", str(size), "-W", timeout_seconds, host]


def _shell_encoding() -> str:
    if IS_WINDOWS:
        return "gbk"
    return sys.getdefaultencoding() or "utf-8"


class PingWorker(threading.Thread):
    """后台持续 ping 的工作线程。"""

    _next_id = 0

    def __init__(self, host: str, size: int, interval_ms: int, timeout_ms: int, count: int, app):
        super().__init__(daemon=True)
        self.worker_id = PingWorker._next_id
        PingWorker._next_id += 1
        self.host = host
        self.size = size
        self.interval_ms = interval_ms
        self.timeout_ms = timeout_ms
        self.count = count  # 0 表示无限次
        self.app = app
        self._stop_event = threading.Event()
        self.seq = 0
        self._proc = None  # 当前正在运行的子进程（用于停止时强杀）

    def stop(self):
        self._stop_event.set()
        # 立即终止阻塞中的 ping 子进程，避免长时间挂起
        proc = self._proc
        if proc is not None:
            try:
                if IS_WINDOWS:
                    # 终止整个进程树（ping.exe 可能在子进程中）
                    subprocess.call(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                    )
                else:
                    proc.kill()
            except Exception:
                pass

    def stopped(self) -> bool:
        return self._stop_event.is_set()

    def run(self):
        while not self.stopped():
            self.seq += 1
            # 间隔计算不应受系统校时或手动修改时间的影响。
            t_start = time.monotonic()
            try:
                result = ping_once(self.host, self.size, self.timeout_ms, self)
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}

            elapsed_ms = (time.monotonic() - t_start) * 1000
            # 按设定间隔发送，扣除本次 ping 耗时
            wait_ms = max(0, self.interval_ms - elapsed_ms)

            # 若已停止（包括本次 ping 被强杀），丢弃本次结果，不再回调 UI
            if not self.stopped():
                wid = self.worker_id
                self.app.after(
                    0,
                    lambda r=result, s=self.seq, w=wid: self.app.on_ping_result(s, r, w),
                )
                self._stop_event.wait(wait_ms / 1000.0)

            # 达到指定次数后自动停止（count=0 表示持续 ping）
            if self.count and self.seq >= self.count:
                if not self.stopped():
                    wid = self.worker_id
                    self.app.after(0, lambda w=wid: self.app.on_ping_finished(w))
                break


def ping_once(host: str, size: int, timeout_ms: int, worker: "PingWorker | None" = None) -> dict:
    """执行一次 ICMP 回显请求，支持中文/英文输出，并兼容 Windows/macOS/Linux。"""
    cmd = _build_ping_cmd(host, size, timeout_ms)

    # 中文 Windows 的 ping 输出为 GBK/OEM 代码页，优先用对应编码解码
    popen_kwargs = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding=_shell_encoding(),
        errors="replace",
        start_new_session=not IS_WINDOWS,  # Unix 下用进程组便于整体终止
    )
    # Windows 下 ping.exe 是控制台程序，默认会闪出 cmd 黑框；
    # 加 CREATE_NO_WINDOW 让子进程在隐藏窗口中运行，实现静默。
    if IS_WINDOWS:
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
        if worker is not None:
            worker._proc = proc
        try:
            out, err = proc.communicate(timeout=(timeout_ms / 1000.0) + 2)
        except subprocess.TimeoutExpired:
            # Python 层保护超时也必须回收子进程，避免留下孤儿 ping.exe。
            try:
                proc.kill()
            finally:
                proc.communicate()
            return {"ok": False, "error": "请求超时", "host": host}
        finally:
            if worker is not None:
                worker._proc = None
    except Exception as exc:
        return {"ok": False, "error": f"执行 ping 失败: {exc}"}

    combined = (out or "") + (err or "")
    combined_lower = combined.lower()

    # 找不到主机
    if any(s in combined_lower for s in ("could not find host", "ping request could not find host", "找不到主机")):
        return {"ok": False, "error": f"找不到主机 {host}", "host": host}

    # 解析成功回复（兼容中英文）：
    # 英文: Reply from ...: bytes=32 time=4ms TTL=128
    # 中文: 来自 ... 的回复: 字节=32 时间<1ms TTL=128
    # macOS/Linux: 64 bytes from ...: icmp_seq=0 ttl=54 time=23.4 ms
    match = re.search(
        r"(?:(\d+)\s*bytes|(?:bytes|字节)\s*=?\s*(\d+)).*?"
        r"(?:time|时间)\s*[<=]?\s*([\d\.]+)\s*ms",
        combined,
        re.IGNORECASE,
    )
    ttl_match = re.search(r"ttl=(\d+)", combined, re.IGNORECASE)
    if match:
        ttl = int(ttl_match.group(1)) if ttl_match else 0
        return {
            "ok": True,
            "bytes": int(match.group(1) or match.group(2)),
            "time_ms": float(match.group(3)),
            "ttl": ttl,
            "host": host,
        }

    # 目标不可达 / 请求超时 / 通用失败
    if any(s in combined_lower for s in ("destination host unreachable", "无法访问目标主机")):
        return {"ok": False, "error": "目标主机不可达", "host": host}
    if any(s in combined_lower for s in ("request timed out", "请求超时")) or re.search(
        r"\b100(?:\.0+)?%\s*(?:packet\s+)?loss\b", combined_lower
    ):
        return {"ok": False, "error": "请求超时", "host": host}

    return {"ok": False, "error": "未知的 ping 失败", "host": host}


class GoPingApp(ttk.Frame):
    def __init__(self, master: tk.Tk):
        super().__init__(master, style="Body.TFrame")
        self.master = master
        self.master.title("Ping 工具")
        # 按系统缩放比例设置窗口，但不超过当前屏幕可用范围。
        screen_w = self.master.winfo_screenwidth()
        screen_h = self.master.winfo_screenheight()
        max_w = max(1, screen_w - int(80 * DPI_SCALE))
        max_h = max(1, screen_h - int(120 * DPI_SCALE))
        w = min(int(980 * DPI_SCALE), max_w)
        h = min(int(880 * DPI_SCALE), max_h)
        self.master.geometry(f"{w}x{h}")
        # 允许缩到较小尺寸，内部组件已做自适应（填充/均分），避免内容被裁切
        self.master.minsize(min(int(560 * DPI_SCALE), max_w), min(int(420 * DPI_SCALE), max_h))
        self.master.configure(bg=COLOR_BG)
        self._set_icon()
        self._setup_style()

        self.worker: PingWorker | None = None
        self.running = False
        self.current_worker_id: int | None = None  # 当前会话的 worker id（用于丢弃过期回调）
        self._after_ids: list = []  # 记录的 after 回调 id（关闭时统一取消）
        self._destroyed = False

        # 统计
        self.sent = 0
        self.received = 0
        self.lost = 0
        self.min_ms: float | None = None
        self.avg_ms: float | None = None
        self.max_ms: float | None = None
        self.test_started_at: float | None = None
        self.test_ended_at: float | None = None
        self.test_started_wall: datetime | None = None  # 真实墙钟时间，用于日志
        self.test_ended_wall: datetime | None = None

        # 图表/日志历史
        self.history = deque(maxlen=MAX_GRAPH_POINTS)
        self.log_lines = deque(maxlen=MAX_LOG_LINES)
        self.graph_start = 0
        self.graph_window = GRAPH_WINDOW
        self.auto_scroll = True
        self.interval_sec: float | None = None  # 不再使用（保留以防外部引用）
        self._pending_refresh = False

        self._build_menu()
        self._build_ui()
        self._set_status("就绪：请输入主机名或 IP 地址，然后点击“开始 Ping”。", "idle")
        self._update_clock()

    # ---------- 界面构建 ----------
    def _set_icon(self):
        try:
            self.master.iconbitmap(default=ICON_PATH)
        except tk.TclError:
            pass  # 图标文件不存在时忽略

    def _setup_style(self):
        style = ttk.Style(self.master)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        # 缩放后的字号
        fs = lambda n: max(8, int(round(n * DPI_SCALE)))

        # 基础容器
        style.configure("Body.TFrame", background=COLOR_BG)
        style.configure("Card.TFrame", background=COLOR_CARD)
        style.configure("TLabel", background=COLOR_BG, foreground=COLOR_TEXT, font=(FONT_FAMILY, fs(10)))
        style.configure("Card.TLabel", background=COLOR_CARD, foreground=COLOR_MUTED, font=(FONT_FAMILY, fs(9)))

        # 卡片式分组框
        style.configure(
            "Card.TLabelframe",
            background=COLOR_CARD,
            bordercolor=COLOR_BORDER,
            lightcolor=COLOR_BORDER,
            darkcolor=COLOR_BORDER,
            relief=tk.FLAT,
            borderwidth=1,
        )
        style.configure(
            "Card.TLabelframe.Label",
            background=COLOR_CARD,
            foreground=COLOR_ACCENT,
            font=(FONT_FAMILY, fs(10), "bold"),
            padding=(int(10 * DPI_SCALE), int(6 * DPI_SCALE)),
        )

        # 按钮
        style.configure(
            "TButton",
            font=(FONT_FAMILY, fs(10)),
            padding=(int(12 * DPI_SCALE), int(5 * DPI_SCALE)),
            background=COLOR_CARD,
            foreground=COLOR_TEXT,
            bordercolor=COLOR_BORDER,
            focuscolor=COLOR_ACCENT,
        )
        style.map("TButton", background=[("active", "#e8edf5")])
        style.configure(
            "Success.TButton",
            font=(FONT_FAMILY, fs(10), "bold"),
            padding=(int(22 * DPI_SCALE), int(8 * DPI_SCALE)),
            background=COLOR_OK,
            foreground="#ffffff",
            borderwidth=0,
        )
        style.map("Success.TButton", background=[("active", COLOR_OK_HOVER)])
        style.configure(
            "Danger.TButton",
            font=(FONT_FAMILY, fs(10), "bold"),
            padding=(int(22 * DPI_SCALE), int(8 * DPI_SCALE)),
            background=COLOR_DANGER,
            foreground="#ffffff",
            borderwidth=0,
        )
        style.map("Danger.TButton", background=[("active", COLOR_DANGER_HOVER)])

        # 输入控件
        style.configure(
            "TSpinbox",
            fieldbackground=COLOR_CARD,
            background=COLOR_CARD,
            foreground=COLOR_TEXT,
            bordercolor=COLOR_BORDER,
            lightcolor=COLOR_BORDER,
            darkcolor=COLOR_BORDER,
            arrowcolor=COLOR_ACCENT,
            padding=(int(6 * DPI_SCALE), int(4 * DPI_SCALE)),
            font=(FONT_FAMILY, fs(10)),
        )
        style.map("TSpinbox", bordercolor=[("focus", COLOR_ACCENT)])
        style.configure(
            "TCombobox",
            fieldbackground=COLOR_CARD,
            background=COLOR_CARD,
            foreground=COLOR_TEXT,
            bordercolor=COLOR_BORDER,
            lightcolor=COLOR_BORDER,
            darkcolor=COLOR_BORDER,
            arrowcolor=COLOR_ACCENT,
            padding=(int(6 * DPI_SCALE), int(4 * DPI_SCALE)),
            font=(FONT_FAMILY, fs(10)),
            selectbackground=COLOR_ACCENT,
            selectforeground="#ffffff",
        )
        style.map("TCombobox", bordercolor=[("focus", COLOR_ACCENT)])

        # 滚动条
        style.configure(
            "Vertical.TScrollbar",
            background=COLOR_BORDER,
            troughcolor=COLOR_CARD,
            bordercolor=COLOR_CARD,
            arrowcolor=COLOR_MUTED,
        )
        style.configure(
            "Horizontal.TScrollbar",
            background=COLOR_BORDER,
            troughcolor=COLOR_CARD,
            bordercolor=COLOR_CARD,
            arrowcolor=COLOR_MUTED,
        )

    def _build_menu(self):
        menubar = tk.Menu(self.master)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="导出日志", command=self._export_log)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self._close)
        menubar.add_cascade(label="文件", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="关于", command=self._show_about)
        help_menu.add_command(label="延迟说明", command=self._show_latency_guide)
        menubar.add_cascade(label="帮助", menu=help_menu)

        self.master.config(menu=menubar)

    def _build_ui(self):
        self.pack(fill=tk.BOTH, expand=True)

        # ---- 顶部标题栏 ----
        header = tk.Frame(self, bg=COLOR_HEADER, height=int(60 * DPI_SCALE))
        header.pack(fill=tk.X)
        header.pack_propagate(False)

        tk.Label(
            header, text="Ping 工具", bg=COLOR_HEADER, fg="#ffffff",
            font=(FONT_FAMILY, int(14 * DPI_SCALE), "bold"),
        ).pack(side=tk.LEFT, padx=int(20 * DPI_SCALE), pady=int(14 * DPI_SCALE))
        tk.Label(
            header, text="网络延迟监测", bg=COLOR_HEADER, fg="#9db3d1",
            font=(FONT_FAMILY, int(9 * DPI_SCALE)),
        ).pack(side=tk.LEFT, pady=int(17 * DPI_SCALE))

        self.status_badge = tk.Label(
            header, text="● 就绪", bg="#4b5f77", fg="#ffffff",
            font=(FONT_FAMILY, int(9 * DPI_SCALE), "bold"),
            padx=int(12 * DPI_SCALE), pady=int(4 * DPI_SCALE),
        )
        self.status_badge.pack(side=tk.RIGHT, padx=int(20 * DPI_SCALE), pady=int(14 * DPI_SCALE))

        # ---- 底部状态栏 ----
        statusbar = tk.Frame(self, bg=COLOR_CARD, height=int(30 * DPI_SCALE))
        statusbar.pack(fill=tk.X, side=tk.BOTTOM)
        statusbar.pack_propagate(False)
        # 右下角日期时间
        self.clock_var = tk.StringVar(value="")
        tk.Label(
            statusbar, textvariable=self.clock_var, bg=COLOR_CARD, fg=COLOR_MUTED,
            font=(FONT_FAMILY, int(9 * DPI_SCALE)), anchor="e",
        ).pack(side=tk.RIGHT, padx=int(14 * DPI_SCALE), pady=int(6 * DPI_SCALE))
        self.status_var = tk.StringVar(value="")
        tk.Label(
            statusbar, textvariable=self.status_var, bg=COLOR_CARD, fg=COLOR_MUTED,
            font=(FONT_FAMILY, int(9 * DPI_SCALE)), anchor="w",
        ).pack(side=tk.LEFT, fill=tk.BOTH, padx=int(14 * DPI_SCALE), pady=int(6 * DPI_SCALE))

        # ---- 主体（grid 响应式布局）----
        body = ttk.Frame(self, style="Body.TFrame")
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=0)  # 控制栏（固定高度）
        body.rowconfigure(1, weight=3)
        body.rowconfigure(2, weight=4)

        self._build_control_bar(body)
        self._build_middle_panels(body)
        self._build_graph(body)

        self._update_stats_text()

    def _build_control_bar(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame")
        card.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        # 所有列均分宽度，便于窗口变窄时输入控件同步收缩
        for c in range(6):
            card.columnconfigure(c, weight=1)

        def add_field(column, label, var, low, high, width):
            ttk.Label(card, text=label, style="Card.TLabel").grid(
                row=0, column=column, sticky="w", padx=(10, 0), pady=(10, 2))
            spin = ttk.Spinbox(card, from_=low, to=high, textvariable=var, width=width)
            spin.grid(row=1, column=column, sticky="ew", padx=(10, 8), pady=(0, 10))
            return spin

        ttk.Label(card, text="主机名或 IP 地址", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(14, 0), pady=(10, 2))
        self.host_history = [DEFAULT_HOST]
        self.host_var = tk.StringVar(value=DEFAULT_HOST)
        self.host_combo = ttk.Combobox(card, textvariable=self.host_var, width=12, values=self.host_history)
        self.host_combo.grid(row=1, column=0, sticky="ew", padx=(14, 8), pady=(0, 10))

        self.size_var = tk.StringVar(value=str(DEFAULT_SIZE))
        self.size_spin = add_field(1, "包大小", self.size_var, 1, 65500, 6)

        self.interval_var = tk.StringVar(value=str(DEFAULT_INTERVAL))
        self.interval_spin = add_field(2, "间隔(ms)", self.interval_var, 10, 60000, 6)

        self.timeout_var = tk.StringVar(value=str(DEFAULT_TIMEOUT))
        self.timeout_spin = add_field(3, "超时(ms)", self.timeout_var, 100, 60000, 6)

        self.count_var = tk.StringVar(value=str(DEFAULT_COUNT))
        self.count_spin = add_field(4, "次数(0=持续)", self.count_var, 0, 99999, 6)

        self.ping_button = ttk.Button(
            card, text="开始 Ping", style="Success.TButton", command=self._toggle_ping)
        self.ping_button.grid(row=0, column=5, rowspan=2, sticky="ns", padx=(8, 14), pady=(6, 10))

    def _build_middle_panels(self, parent):
        middle_pane = tk.PanedWindow(
            parent, orient=tk.HORIZONTAL, sashrelief=tk.FLAT, sashwidth=8, bg=COLOR_BG)
        middle_pane.grid(row=1, column=0, sticky="nsew", padx=14, pady=6)

        # 统计面板（两列）
        stats_frame = ttk.LabelFrame(middle_pane, text="统计信息", style="Card.TLabelframe")
        stats_cols = tk.Frame(stats_frame, bg=COLOR_CARD)
        stats_cols.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        stats_text_common = dict(
            wrap=tk.WORD,
            height=10,
            state=tk.DISABLED,
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=COLOR_BORDER,
            highlightcolor=COLOR_ACCENT,
            insertbackground=COLOR_TEXT,
            padx=14,
            pady=10,
            font=(FONT_FAMILY, 10),
        )
        self.stats_text_left = tk.Text(stats_cols, width=1, **stats_text_common)
        self.stats_text_right = tk.Text(stats_cols, width=1, **stats_text_common)
        self.stats_text_left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.stats_text_right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 0))
        middle_pane.add(stats_frame, minsize=120, width=550)

        # 日志面板
        log_frame = ttk.LabelFrame(middle_pane, text="Ping 日志", style="Card.TLabelframe")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)  # 文本区自适应
        self.log_text = tk.Text(
            log_frame,
            wrap=tk.WORD,
            height=10,
            state=tk.DISABLED,
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=COLOR_BORDER,
            highlightcolor=COLOR_ACCENT,
            insertbackground=COLOR_TEXT,
            padx=12,
            pady=8,
            font=(FONT_MONO, 9),
        )
        # 日志标签样式只需配置一次
        self.log_text.tag_config("normal", foreground=COLOR_TEXT, font=(FONT_MONO, 9))
        self.log_text.tag_config("timeout", foreground=COLOR_DANGER, font=(FONT_MONO, 9))
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.config(yscrollcommand=log_scroll.set)
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=(10, 0), pady=8)
        # 滚动条固定靠右，始终可见
        log_scroll.grid(row=0, column=1, sticky="ns", padx=(0, 6), pady=8)
        middle_pane.add(log_frame, minsize=200, width=300)

    def _build_graph(self, parent):
        graph_frame = ttk.LabelFrame(parent, text="响应时间图", style="Card.TLabelframe")
        graph_frame.grid(row=2, column=0, sticky="nsew", padx=int(14 * DPI_SCALE), pady=(int(6 * DPI_SCALE), int(14 * DPI_SCALE)))

        chart_controls = ttk.Frame(graph_frame, style="Card.TFrame")
        chart_controls.pack(fill=tk.X, padx=int(12 * DPI_SCALE), pady=(int(8 * DPI_SCALE), 0))
        ttk.Label(chart_controls, text="图表类型:", style="Card.TLabel").pack(side=tk.LEFT)
        self.chart_mode_var = tk.StringVar(value="柱状图")
        self.chart_mode_combo = ttk.Combobox(
            chart_controls,
            textvariable=self.chart_mode_var,
            values=("折线图", "柱状图"),
            state="readonly",
            width=8,
        )
        self.chart_mode_combo.pack(side=tk.LEFT, padx=(6, 0))
        self.chart_mode_combo.bind("<<ComboboxSelected>>", self._on_chart_mode_changed)

        self.chart_info_var = tk.StringVar(value="")
        ttk.Label(chart_controls, textvariable=self.chart_info_var, style="Card.TLabel").pack(side=tk.RIGHT)

        # 画布 DPI 跟随系统缩放，保证高分屏下图表清晰不模糊
        self.fig = Figure(figsize=(8, 3), dpi=int(100 * DPI_SCALE), facecolor=COLOR_CHART_BG)
        self.ax = self.fig.add_subplot(111)
        self._apply_axes_style()
        self.fig.tight_layout()

        self.canvas = FigureCanvasTkAgg(self.fig, master=graph_frame)

        # 图表横向滚动条（固定视口，左右滚动查看历史）。
        # 先布局滚动条，让其在窗口较矮或高 DPI 下始终保留可见高度。
        scroll_container = tk.Frame(graph_frame, bg=COLOR_CHART_BG, height=max(24, int(30 * DPI_SCALE)))
        scroll_container.pack(fill=tk.X, padx=int(10 * DPI_SCALE), pady=(0, int(10 * DPI_SCALE)))
        scroll_container.pack_propagate(False)
        tk.Label(
            scroll_container,
            text="← 拖动查看历史 →",
            bg=COLOR_CHART_BG,
            fg=COLOR_MUTED,
            font=(FONT_FAMILY, int(8 * DPI_SCALE)),
        ).pack(side=tk.LEFT, padx=int(8 * DPI_SCALE), pady=int(2 * DPI_SCALE))
        self.graph_scroll = tk.Scrollbar(
            scroll_container,
            orient=tk.HORIZONTAL,
            width=max(16, int(20 * DPI_SCALE)),
            command=self._on_graph_scroll,
            bg=COLOR_CARD,
            troughcolor=COLOR_CHART_BG,
            activebackground=COLOR_ACCENT,
            highlightthickness=0,
            relief=tk.FLAT,
        )
        self.graph_scroll.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=2, pady=2)
        self.canvas.get_tk_widget().pack(
            fill=tk.BOTH,
            expand=True,
            padx=int(10 * DPI_SCALE),
            pady=(int(4 * DPI_SCALE), int(4 * DPI_SCALE)),
        )
        # 窗口大小变化时重绘图表，使图表自适应新的画布尺寸
        self.canvas.get_tk_widget().bind("<Configure>", self._on_canvas_resize)

    def _apply_axes_style(self):
        self.ax.set_facecolor(COLOR_CHART_BG)
        self.ax.set_ylabel("ms")
        self.ax.set_xlabel("时间")
        self.ax.grid(True, linestyle="--", alpha=0.6, color=COLOR_CHART_GRID)
        self.ax.tick_params(colors=COLOR_MUTED, labelsize=int(8 * DPI_SCALE))
        for spine in self.ax.spines.values():
            spine.set_color(COLOR_BORDER)

    # ---------- 状态显示 ----------
    def _set_status(self, text: str, state: str = "idle"):
        dot, color = BADGE_STYLES.get(state, BADGE_STYLES["idle"])
        self.status_badge.config(text=dot, bg=color)
        self.status_var.set(text)

    def _after(self, ms: int, callback):
        """带追踪的 after，便于关闭时统一取消，避免窗口销毁后回调报错。"""
        aid_box = []

        def tracked_callback():
            try:
                callback()
            finally:
                if aid_box:
                    try:
                        self._after_ids.remove(aid_box[0])
                    except ValueError:
                        pass

        aid = self.master.after(ms, tracked_callback)
        aid_box.append(aid)
        self._after_ids.append(aid)
        return aid

    def _update_clock(self):
        """每秒刷新右下角日期时间及运行中的测试时长。"""
        self.clock_var.set(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        if self.running:
            self._update_stats_text()
        self._after(1000, self._update_clock)

    # ---------- 动作 ----------
    def _toggle_ping(self):
        if self.running:
            self._stop_ping()
        else:
            self._start_ping()

    def _start_ping(self):
        host = self.host_var.get().strip()
        if not host:
            messagebox.showwarning("输入错误", "请输入主机名或 IP 地址。")
            return

        try:
            size = int(self.size_var.get())
            interval = int(self.interval_var.get())
            timeout = int(self.timeout_var.get())
            count = int(self.count_var.get())
        except ValueError:
            messagebox.showwarning("输入错误", "包大小、间隔、超时和次数必须是整数。")
            return

        # 输入范围校验（防止超出 ping 命令允许范围或产生异常行为）
        size = max(1, min(65500, size))
        interval = max(10, min(60000, interval))
        timeout = max(100, min(60000, timeout))
        count = max(0, min(99999, count))

        # 更新主机历史（最多保留 10 条，去重）
        if host not in self.host_history:
            self.host_history.insert(0, host)
            self.host_history = self.host_history[:10]
            self.host_combo.config(values=self.host_history)

        # 重置统计
        self.sent = 0
        self.received = 0
        self.lost = 0
        self.min_ms = None
        self.avg_ms = None
        self.max_ms = None
        self.test_started_at = time.monotonic()
        self.test_ended_at = None
        self.test_started_wall = datetime.now()  # 真实开始时间
        self.test_ended_wall = None
        self.history.clear()
        self.log_lines.clear()
        self.graph_start = 0
        self.auto_scroll = True
        self._clear_log()
        self._update_stats_text()

        self.running = True
        self.ping_button.config(text="停止", style="Danger.TButton")
        self._set_controls_state(tk.DISABLED)
        self._set_status(f"正在 Ping {host} ...", "running")

        self.worker = PingWorker(host, size, interval, timeout, count, self)
        self.current_worker_id = self.worker.worker_id
        self.worker.start()

    def _stop_ping(self, finished: bool = False):
        if self.test_started_at is not None and self.test_ended_at is None:
            self.test_ended_at = time.monotonic()
            self.test_ended_wall = datetime.now()  # 真实结束时间
        self.running = False
        if self.worker:
            self.worker.stop()
            # 等待线程真正退出，避免窗口关闭时遗留僵尸/孤儿进程
            try:
                self.worker.join(timeout=1.0)
            except Exception:
                pass
            self.worker = None
        self.current_worker_id = None
        self.ping_button.config(text="开始 Ping", style="Success.TButton")
        self._set_controls_state(tk.NORMAL)
        if finished:
            self._set_status(
                f"完成：共发送 {self.sent} 次，接收 {self.received} 次，丢失 {self.lost} 次。", "idle")
        else:
            self._set_status("已停止。", "stopped")
        # 停止后强制重绘一次，刷新统计与图表显示
        self._update_stats_text()
        self._update_graph()

    def on_ping_finished(self, worker_id: int = -1):
        """达到设定次数后由工作线程回调，自动停止。"""
        # worker_id 不匹配说明是过期会话的回调，忽略
        if worker_id != self.current_worker_id:
            return
        if self.running:
            self._stop_ping(finished=True)

    def _set_controls_state(self, state: str):
        for w in (self.host_combo, self.size_spin, self.interval_spin, self.timeout_spin, self.count_spin):
            w.config(state=state)

    def _clear_log(self):
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)

    # ---------- 结果处理 ----------
    def on_ping_result(self, seq: int, result: dict, worker_id: int = -1):
        # worker_id 不匹配说明是过期会话（已停止/重启）的回调，直接丢弃，避免数据串扰
        if worker_id != self.current_worker_id:
            return
        host = result.get("host", self.host_var.get().strip())
        self.sent += 1
        timestamp = time.time()

        if result["ok"]:
            self.received += 1
            ms = result["time_ms"]
            ttl = result["ttl"]
            self._append_history(seq, timestamp, ms)

            self.min_ms = ms if self.min_ms is None else min(self.min_ms, ms)
            self.max_ms = ms if self.max_ms is None else max(self.max_ms, ms)
            # 运行平均
            if self.avg_ms is None:
                self.avg_ms = ms
            else:
                self.avg_ms = (self.avg_ms * (self.received - 1) + ms) / self.received

            line = f"[{seq}] 来自 {host} 的回复: 字节={result['bytes']} 时间={ms}ms TTL={ttl}"
        else:
            self.lost += 1
            error = result.get("error", "未知失败")
            self._append_history(seq, timestamp, None, error)
            line = f"[{seq}] {error}。"

        self.log_lines.append(line)
        self._append_log(line)
        # 高频刷新时做合并：最新一次立即刷新，其余以 ~150ms 节流，降低卡顿
        if self._pending_refresh:
            return
        self._pending_refresh = True
        self._after(150, self._do_refresh)

    def _do_refresh(self):
        self._pending_refresh = False
        if not self.running:
            return
        self._update_stats_text()
        self._auto_scroll_graph()
        self._update_graph()
        self._set_status(
            "已发送 %d 次，接收 %d 次，丢失 %d 次，平均延迟 %s ms。"
            % (self.sent, self.received, self.lost, self._fmt_ms(self.avg_ms)),
            "running",
        )

    def _append_log(self, line: str):
        self.log_text.config(state=tk.NORMAL)
        # Text 控件不受 deque 限制；删除最旧一行，避免长时间运行持续占用内存。
        if int(self.log_text.index("end-1c").split(".")[0]) > MAX_LOG_LINES:
            self.log_text.delete("1.0", "2.0")
        is_timeout = "请求超时" in line or "失败" in line
        if is_timeout:
            self.log_text.insert(tk.END, line + "\n", "timeout")
        else:
            self.log_text.insert(tk.END, line + "\n", "normal")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _update_stats_text(self):
        host = self.host_var.get().strip()
        loss_pct = (self.lost / self.sent * 100) if self.sent else 0.0
        start_str = self.test_started_wall.strftime("%Y-%m-%d %H:%M:%S") if self.test_started_wall else "-"
        end_str = self.test_ended_wall.strftime("%Y-%m-%d %H:%M:%S") if self.test_ended_wall else "-"

        for txt in (self.stats_text_left, self.stats_text_right):
            txt.config(state=tk.NORMAL)
            txt.delete("1.0", tk.END)
            txt.tag_config("label", foreground=COLOR_MUTED, font=(FONT_FAMILY, int(10 * DPI_SCALE)))
            txt.tag_config("value", foreground=COLOR_TEXT, font=(FONT_FAMILY, int(10 * DPI_SCALE), "bold"))
            txt.tag_config("bad", foreground=COLOR_DANGER, font=(FONT_FAMILY, int(10 * DPI_SCALE), "bold"))
            txt.tag_config("good", foreground=COLOR_OK, font=(FONT_FAMILY, int(10 * DPI_SCALE), "bold"))

        # 第一列：目标主机、测试开始时间、测试结束时间、总测试时间
        # 元组第四项为 True 表示值另起一行显示（label 与 value 分两行）
        left_rows = [
            ("目标主机", host, "value", False),
            ("测试开始时间", start_str, "value", True),
            ("测试结束时间", end_str, "value", True),
            ("总测试时间", self._fmt_duration(), "value", False),
        ]
        # 第二列：发送包数(第一行)、接收包数、丢失包数、最小/平均/最大响应
        right_rows = [
            ("发送包数", str(self.sent), "value", False),
            ("接收包数", str(self.received), "value", False),
            ("丢失包数", f"{self.lost} ({loss_pct:.2f}%)",
             "bad" if (self.sent and loss_pct > 0) else "good", False),
            ("最小响应", f"{self._fmt_ms(self.min_ms)} ms", "value", False),
            ("平均响应", f"{self._fmt_ms(self.avg_ms)} ms", "value", False),
            ("最大响应", f"{self._fmt_ms(self.max_ms)} ms", "value", False),
        ]
        for label, value, tag, wrap in left_rows:
            self.stats_text_left.insert(tk.END, f"{label}:", "label")
            if wrap:
                self.stats_text_left.insert(tk.END, "\n" + value + "\n", tag)
            else:
                self.stats_text_left.insert(tk.END, "  " + value + "\n", tag)
        for label, value, tag, wrap in right_rows:
            self.stats_text_right.insert(tk.END, f"{label}:", "label")
            if wrap:
                self.stats_text_right.insert(tk.END, "\n" + value + "\n", tag)
            else:
                self.stats_text_right.insert(tk.END, "  " + value + "\n", tag)

        self.stats_text_left.config(state=tk.DISABLED)
        self.stats_text_right.config(state=tk.DISABLED)

    @staticmethod
    def _fmt_ms(value: float | None) -> str:
        return f"{value:.0f}" if value is not None else "-"

    def _fmt_duration(self) -> str:
        if self.test_started_at is None:
            return "-"
        ended_at = self.test_ended_at if self.test_ended_at is not None else time.monotonic()
        total_seconds = max(0, int(ended_at - self.test_started_at))
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    # ---------- 图表 ----------
    def _chart_mode(self) -> str:
        return "bar" if self.chart_mode_var.get() == "柱状图" else "line"

    def _on_chart_mode_changed(self, event=None):
        self._update_graph()

    def _on_graph_scroll(self, *args):
        """用户拖动/点击图表滚动条时切换视口。"""
        max_start = max(0, len(self.history) - self.graph_window)
        if len(args) >= 2 and args[0] == "moveto":
            try:
                frac = float(args[1])
            except ValueError:
                return
            self.graph_start = int(round(frac * max_start))
        elif len(args) >= 3 and args[0] == "scroll":
            units = int(args[1])
            step = 5 if args[2] == "units" else self.graph_window
            self.graph_start += units * step
        else:
            return
        self.graph_start = max(0, min(self.graph_start, max_start))
        self.auto_scroll = self.graph_start >= max_start
        self._update_graph()

    def _auto_scroll_graph(self):
        """新数据到达时：若处于自动跟随模式则滚动到最右端。"""
        max_start = max(0, len(self.history) - self.graph_window)
        if self.auto_scroll:
            self.graph_start = max_start
        self._update_graph_scrollbar(max_start)

    def _update_graph_scrollbar(self, max_start: int):
        total = max_start + self.graph_window
        if total <= 0:
            self.graph_scroll.set(0, 1)
            return
        first = self.graph_start / total
        last = min(1.0, (self.graph_start + self.graph_window) / total)
        self.graph_scroll.set(first, last)

    def _append_history(self, seq: int, timestamp: float, ms: float | None, error: str = ""):
        """保存带真实序号的图表样本；deque 截断后序号仍可追溯。"""
        self.history.append((seq, timestamp, ms, error))

    def _update_graph(self):
        if not self.history:
            return

        history = list(self.history)
        max_start = max(0, len(history) - self.graph_window)
        self.graph_start = max(0, min(self.graph_start, max_start))
        start = self.graph_start
        end = min(len(history), start + self.graph_window)
        window_history = history[start:end]
        first_seq = window_history[0][0]
        last_seq = window_history[-1][0]
        window_size = len(window_history)

        self.ax.clear()
        self._apply_axes_style()

        xs = [seq for seq, _, ms, _ in window_history if ms is not None]
        vals = [ms for _, _, ms, _ in window_history if ms is not None]
        lost_xs = [seq for seq, _, ms, _ in window_history if ms is None]
        if self._chart_mode() == "bar":
            if xs:
                self.ax.bar(xs, vals, color=COLOR_OK, width=0.85)
        elif xs:
            self.ax.plot(xs, vals, color=COLOR_OK, linewidth=1.4, marker="o", markersize=3)

        top = max(vals) * 1.2 + 1 if vals else 1
        self.ax.set_ylim(bottom=0, top=top)
        if lost_xs:
            self.ax.scatter(lost_xs, [top * 0.05] * len(lost_xs), color=COLOR_DANGER,
                            marker="x", s=42, linewidths=1.6, label="丢包", zorder=4)
            self.ax.legend(loc="upper right", frameon=False, fontsize=int(8 * DPI_SCALE))

        if self.max_ms is not None and self.max_ms > max(vals, default=0):
            self.ax.annotate(f"全程峰值 {self._fmt_ms(self.max_ms)} ms",
                             xy=(0.01, 0.98), xycoords="axes fraction", va="top",
                             color=COLOR_MUTED, fontsize=int(8 * DPI_SCALE))

        self.ax.set_xlim(first_seq - 0.5, last_seq + 0.5)
        step = max(1, window_size // 10)
        self.ax.set_xticks([window_history[i][0] for i in range(0, window_size, step)])
        self.ax.set_xlabel(f"第 {first_seq} - {last_seq} 次")
        self.chart_info_var.set(
            f"保留最近 {len(history)} 个数据点，当前显示第 {first_seq}-{last_seq} 次"
        )
        self._update_graph_scrollbar(max_start)
        self.canvas.draw_idle()

    def _on_canvas_resize(self, _event=None):
        """窗口缩放时重绘图表以贴合新画布尺寸（窗口销毁后不再重绘）。"""
        if self._destroyed:
            return
        self.canvas.draw_idle()

    def _export_log(self):
        """将本次测试结果导出为带日期时间的 log 文件。"""
        # 导出文件默认以“当前时间”命名（即使尚未开始测试也可导出当前日志）。
        now = datetime.now()
        ts = now.strftime("%Y%m%d_%H%M%S")
        default_name = f"goping_log_{ts}.log"
        path = os.path.join(APP_DIR, default_name)

        host = self.host_var.get().strip()
        loss_pct = (self.lost / self.sent * 100) if self.sent else 0.0
        start_str = self.test_started_wall.strftime("%Y-%m-%d %H:%M:%S") if self.test_started_wall else "未开始"
        end_str = self.test_ended_wall.strftime("%Y-%m-%d %H:%M:%S") if self.test_ended_wall else "尚未结束"

        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("=" * 60 + "\n")
                f.write("GoPing 测试日志\n")
                f.write("导出时间: %s\n" % now.strftime("%Y-%m-%d %H:%M:%S"))
                f.write("测试开始时间: %s\n" % start_str)
                f.write("测试结束时间: %s\n" % end_str)
                f.write("-" * 60 + "\n")
                f.write("目标主机: %s\n" % host)
                f.write("包大小: %s 字节\n" % self.size_var.get())
                f.write("间隔: %s ms\n" % self.interval_var.get())
                f.write("超时: %s ms\n" % self.timeout_var.get())
                f.write("次数(0=持续): %s\n" % self.count_var.get())
                f.write("-" * 60 + "\n")
                f.write("发送包数: %d\n" % self.sent)
                f.write("接收包数: %d\n" % self.received)
                f.write("丢失包数: %d (%.2f%%)\n" % (self.lost, loss_pct))
                f.write("最小响应: %s ms\n" % self._fmt_ms(self.min_ms))
                f.write("平均响应: %s ms\n" % self._fmt_ms(self.avg_ms))
                f.write("最大响应: %s ms\n" % self._fmt_ms(self.max_ms))
                f.write("=" * 60 + "\n")
                f.write("Ping 日志明细:\n")
                if self.log_lines:
                    f.write("\n".join(self.log_lines) + "\n")
                else:
                    f.write("(无日志)\n")
        except Exception as exc:
            messagebox.showerror("导出失败", f"无法写入日志文件:\n{path}\n\n{exc}")
            return

        messagebox.showinfo("导出成功", f"日志已导出到:\n{path}")

    def _show_about(self):
        messagebox.showinfo(
            "关于",
            "Ping 工具\n一个轻量级的 Ping 图形界面工具。\n基于 Python、tkinter 和 matplotlib 开发。",
        )

    def _show_latency_guide(self):
        """说明约 100 ms Ping 延迟在常见场景中的参考意义。"""
        messagebox.showinfo(
            "延迟说明（以约 100 ms 为例）",
            "不同网络场景下，100 ms 延迟的参考评价：\n\n"
            "内网（LAN）\n"
            "同机房或同公司内网通常约为 1–5 ms；100 ms 可能意味着\n"
            "交换机拥堵、网线问题、网卡问题或网络路径异常。\n\n"
            "公网（国内跨城市）\n"
            "通常正常但偏慢。国内跨地域或跨运营商常见约为 20–50 ms；\n"
            "100 ms 往往表示距离较远或链路质量一般。\n\n"
            "公网（国际链路）\n"
            "通常非常快。中国到美国等跨国链路常见约为 150–300 ms；\n"
            "100 ms 一般意味着专线或较优的国际线路。\n\n"
            "游戏体验\n"
            "通常勉强可玩。MOBA/FPS 通常要求低于 50 ms；100 ms 时\n"
            "可能有明显的操作延迟、人物漂移或技能响应变慢。\n\n"
            "视频与网页浏览\n"
            "通常完全无感。此类应用主要受带宽、缓存与服务器响应影响。\n\n"
            "提示：以上是经验参考。Ping 为 ICMP 往返延迟，不完全等同于\n"
            "网页、游戏或下载的实际体验；还需结合丢包率、抖动和带宽判断。",
        )

    def destroy(self):
        # 取消所有 pending 的 after 回调，避免窗口销毁后触发 TclError
        for aid in self._after_ids:
            try:
                self.master.after_cancel(aid)
            except Exception:
                pass
        self._after_ids.clear()
        self._stop_ping()
        self._destroyed = True
        super().destroy()

    def _close(self):
        """统一处理菜单退出与窗口关闭，确保网络子进程先停止。"""
        self._stop_ping()
        self.master.destroy()


def main():
    root = tk.Tk()
    app = GoPingApp(root)

    def on_close():
        app._close()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
