import subprocess
import sys
import os
import urllib.request
import threading
import tkinter as tk
from tkinter import ttk, messagebox
import json
import time as time_module

def get_app_dir():
    """获取应用程序所在目录（兼容PyInstaller打包后的exe）"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

APP_DIR = get_app_dir()

def install_if_missing(package_name, import_name=None):
    """自动安装缺失的包"""
    if import_name is None:
        import_name = package_name
    
    try:
        __import__(import_name)
        return True
    except ImportError:
        print(f"正在安装 {package_name}...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", package_name])
        return True

# 确保依赖已安装
install_if_missing("requests")
install_if_missing("pygame")
install_if_missing("mutagen")
install_if_missing("keyboard")
import requests
import pygame
import keyboard

# 历史记录文件路径
HISTORY_FILE = os.path.join(APP_DIR, "search_history.json")
# 配置文件路径
CONFIG_FILE = os.path.join(APP_DIR, "config.json")

class MusicPlayer:
    def __init__(self, root):
        self.root = root
        self.root.resizable(True, True)
        
        self.songs = []
        self.current_song = None
        self.is_playing = False
        self.is_paused = False  # 暂停状态
        self.paused_position = 0  # 暂停时的播放位置
        self.stop_flag = False
        self.auto_play_index = 0
        # 在类初始化中添加
        self.current_sound = None  # 当前播放的Sound对象
        self.play_start_time = 0  # 播放开始时间
        self.progress_update_id = None  # 进度更新定时器ID
        self.search_history = []  # 搜索历史
        self.search_results = {}  # 缓存搜索结果 {keyword: songs}
        self.current_theme = "dark"  # 当前主题
        self.current_lyrics = []
        self.current_lyric_index = -1
        self.current_lrc = ""
        self.current_temp_file = None  # 当前播放的临时文件路径
        self.floating_lyric_pos = None  # 先初始化，_load_config会覆盖
        self._current_playing_color = "#00ff00"  # 播放行默认颜色（暗主题）
        
        # 加载配置
        self._load_config()
        
        # 加载历史记录
        self._load_history()
        
        # 绑定窗口关闭事件
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        
        # 应用主题
        self._apply_theme(self.current_theme)
        
        self._setup_ui()
        
        # UI创建完成后，再次应用主题确保所有控件颜色正确
        self._apply_theme(self.current_theme)
        
        # 加载完成后更新历史显示
        self._update_history_display()
        
        # 清理所有旧临时文件
        self._cleanup_all_temp_files()
        
        # 默认显示本地歌曲
        self.root.after(100, self._load_local_songs)
        
    def _load_config(self):
        """加载配置"""
        try:
            if os.path.exists(CONFIG_FILE):
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    self.current_theme = config.get("theme", "light")
                    # 加载浮动窗口位置
                    self.floating_lyric_pos = config.get("floating_lyric_pos", None)
                    # 加载歌词播放行颜色
                    self._current_playing_color = config.get("playing_color", "#00ff00")
                    print(f"加载配置成功，浮动窗口位置: {self.floating_lyric_pos}")
            else:
                print(f"配置文件不存在: {CONFIG_FILE}")
        except Exception as e:
            print(f"加载配置失败: {e}")
            self.current_theme = "light"
            self.floating_lyric_pos = None
            self._current_playing_color = "#00ff00"
            
    def _save_config(self):
        """保存配置"""
        try:
            # 保存浮动窗口位置
            if self.floating_lyric_window and self.floating_lyric_window.winfo_exists():
                try:
                    self.floating_lyric_pos = {
                        "x": self.floating_lyric_window.winfo_x(),
                        "y": self.floating_lyric_window.winfo_y()
                    }
                    print(f"保存浮动窗口位置: {self.floating_lyric_pos}")
                except Exception as e:
                    print(f"获取浮动窗口位置失败: {e}")
            
            config = {
                "theme": self.current_theme,
                "playing_color": self._current_playing_color
            }
            if self.floating_lyric_pos:
                config["floating_lyric_pos"] = self.floating_lyric_pos
            
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(config, f, ensure_ascii=False, indent=2)
            print(f"配置已保存到: {CONFIG_FILE}")
        except Exception as e:
            print(f"保存配置失败: {e}")
            
    def _apply_theme(self, theme):
        """应用主题"""
        self.current_theme = theme
        style = ttk.Style()
        
        # 使用同一个基础主题，保持样式一致
        style.theme_use('clam')
        
        if theme == "dark":
            style.configure("TFrame", background="#2d2d2d")
            style.configure("TLabel", background="#2d2d2d", foreground="#ffffff")
            style.configure("TButton", background="#3d3d3d", foreground="#ffffff", font=("Microsoft YaHei", 10))
            style.configure("TLabelframe", background="#2d2d2d", foreground="#ffffff")
            style.configure("TLabelframe.Label", background="#2d2d2d", foreground="#ffffff")
            style.configure("Treeview", background="#1e1e1e", foreground="#ffffff", fieldbackground="#1e1e1e")
            style.configure("Treeview.Heading", background="#3d3d3d", foreground="#ffffff")
            style.configure("TEntry", fieldbackground="#1e1e1e", foreground="#ffffff")
            style.configure("TProgressbar", background="#4CAF50", troughcolor="#3d3d3d")
            style.configure("Lyric.Treeview", background="#1e1e1e", foreground="#ffffff", fieldbackground="#1e1e1e")
            self.root.configure(bg="#2d2d2d")
            if hasattr(self, 'progress_canvas'):
                self.progress_canvas.configure(bg="#3d3d3d", highlightbackground="#555555")
            if hasattr(self, 'lyric_tree'):
                self.lyric_tree.configure(style="Lyric.Treeview")
                self.lyric_tree.tag_configure("normal", foreground="#ffffff", anchor="center")
                self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color, anchor="center")
        else:
            style.configure("TFrame", background="#f0f0f0")
            style.configure("TLabel", background="#f0f0f0", foreground="#000000")
            style.configure("TButton", background="#e0e0e0", foreground="#000000", font=("Microsoft YaHei", 10))
            style.configure("TLabelframe", background="#f0f0f0", foreground="#000000")
            style.configure("TLabelframe.Label", background="#f0f0f0", foreground="#000000")
            style.configure("Treeview", background="#ffffff", foreground="#000000", fieldbackground="#ffffff")
            style.configure("Treeview.Heading", background="#e0e0e0", foreground="#000000")
            style.configure("TEntry", fieldbackground="#ffffff", foreground="#000000")
            style.configure("TProgressbar", background="#4CAF50", troughcolor="#e0e0e0")
            style.configure("Lyric.Treeview", background="#f5f5f5", foreground="#000000", fieldbackground="#f5f5f5")
            self.root.configure(bg="#f0f0f0")
            if hasattr(self, 'progress_canvas'):
                self.progress_canvas.configure(bg="#e0e0e0", highlightbackground="#cccccc")
            if hasattr(self, 'lyric_tree'):
                self.lyric_tree.configure(style="Lyric.Treeview")
                self.lyric_tree.tag_configure("normal", foreground="#333333", anchor="center")
                self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color, anchor="center")
        
        # 刷新进度条显示（如果已创建）
        if hasattr(self, 'progress_canvas'):
            self._update_progress_bar()
        
        # 更新状态栏颜色
        if hasattr(self, 'status_var') and hasattr(self, '_status_bar_widget'):
            if theme == "dark":
                self._status_bar_widget.configure(bg="#2d2d2d", fg="#ffffff")
            else:
                self._status_bar_widget.configure(bg="#4CAF50", fg="white")
        
    def _load_history(self):
        """从文件加载搜索历史"""
        try:
            if os.path.exists(HISTORY_FILE):
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    self.search_history = json.load(f)
        except Exception as e:
            print(f"加载历史记录失败: {e}")
            self.search_history = []
            
    def _save_history(self):
        """保存搜索历史到文件"""
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(self.search_history, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"保存历史记录失败: {e}")
            
    def _on_close(self):
        """窗口关闭时保存历史"""
        self._save_history()
        self._save_config()
        # 停止播放
        self.stop_flag = True
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
            pygame.mixer.quit()
        self.root.destroy()
        
    def _setup_ui(self):
        # 顶部工具栏：搜索框 + 主题切换按钮（同一行）
        top_frame = ttk.Frame(self.root, padding=(10, 5, 10, 0))
        top_frame.pack(fill=tk.X)
        
        ttk.Label(top_frame, text="搜索:").pack(side=tk.LEFT, padx=(0, 5))
        
        self.search_var = tk.StringVar(value="")
        self.search_entry = ttk.Entry(top_frame, textvariable=self.search_var, width=30)
        self.search_entry.pack(side=tk.LEFT, padx=(0, 5))
        self.search_entry.bind("<Return>", lambda e: self._search())
        
        self.search_btn = ttk.Button(top_frame, text="搜索", command=self._search)
        self.search_btn.pack(side=tk.LEFT, padx=5)
        
        # 功能按钮
        self.history_btn = ttk.Button(top_frame, text="📜 搜索历史", command=self._show_history)
        self.history_btn.pack(side=tk.LEFT, padx=5)
        
        self.trending_btn = ttk.Button(top_frame, text="🔥 最新流行", command=self._show_trending)
        self.trending_btn.pack(side=tk.LEFT, padx=5)
        
        self.about_btn = ttk.Button(top_frame, text="ℹ️ 关于", command=self._show_about_dialog)
        self.about_btn.pack(side=tk.LEFT, padx=5)
        
        # 主题切换按钮
        self.theme_var = tk.StringVar(value="🌙" if self.current_theme == "dark" else "☀️")
        self.theme_btn = ttk.Button(top_frame, textvariable=self.theme_var, command=self._toggle_theme, width=3)
        self.theme_btn.pack(side=tk.RIGHT)
        
        # 主内容区域（左侧歌曲列表 + 右侧歌词，可拖拽调整宽度）
        main_paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main_paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        
        # 左侧：歌曲列表区域
        self._left_frame = ttk.Frame(main_paned, width=350)
        main_paned.add(self._left_frame, weight=1)
        
        # 当前搜索关键词标签
        self.current_keyword_var = tk.StringVar(value="")
        self.current_keyword_label = ttk.Label(self._left_frame, textvariable=self.current_keyword_var, 
                                               foreground="gray", font=("Microsoft YaHei", 11))
        self.current_keyword_label.pack(anchor=tk.W)
        
        self.result_title_var = tk.StringVar(value="最新流行歌曲")
        self.result_title_label = ttk.Label(self._left_frame, textvariable=self.result_title_var, 
                                            font=("Microsoft YaHei", 12, "bold"))
        self.result_title_label.pack(anchor=tk.W)
        
        # 页码变量
        self.current_page = 0
        self.max_page = 0
        
        # 创建翻页按钮容器
        page_frame = ttk.Frame(self._left_frame)
        page_frame.pack(fill=tk.X, pady=2)
        
        self.prev_btn = ttk.Button(page_frame, text="⬅ 上一页", command=self._prev_page, state=tk.DISABLED)
        self.prev_btn.pack(side=tk.LEFT, padx=5)
        
        self.page_label = ttk.Label(page_frame, text="第 1 页", foreground="gray")
        self.page_label.pack(side=tk.LEFT, expand=True)
        
        self.next_btn = ttk.Button(page_frame, text="下一页 ➡", command=self._next_page)
        self.next_btn.pack(side=tk.LEFT, padx=5)
        
        # 创建带滚动条的歌曲列表
        list_inner = ttk.Frame(self._left_frame)
        list_inner.pack(fill=tk.BOTH, expand=True, pady=5)
        
        scrollbar = ttk.Scrollbar(list_inner)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 使用Treeview
        self.song_tree = ttk.Treeview(list_inner, columns=("name",), selectmode="browse",
                                       yscrollcommand=scrollbar.set, show="tree")
        self.song_tree.column("#0", width=320, minwidth=250)
        self.song_tree.heading("#0", text="歌曲")
        self.song_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=self.song_tree.yview)
        
        # 右侧：歌词显示区域
        self._right_frame = ttk.Frame(main_paned)
        main_paned.add(self._right_frame, weight=1)
        
        # 右侧标题（添加空标签占位，与左侧关键词标签高度一致）
        self.lyric_empty_label = ttk.Label(self._right_frame, text="", foreground="gray")
        self.lyric_empty_label.pack(anchor=tk.W)
        
        # 歌词标题
        self.lyric_title_var = tk.StringVar(value="歌词")
        ttk.Label(self._right_frame, textvariable=self.lyric_title_var, 
                  font=("Microsoft YaHei", 12, "bold")).pack(anchor=tk.W)
        
        # 歌词控制栏：搜索歌词、保存歌词、删除歌词
        lyric_control_frame = ttk.Frame(self._right_frame)
        lyric_control_frame.pack(fill=tk.X, pady=2)
        
        self.search_lyrics_btn = ttk.Button(lyric_control_frame, text="🔍 搜索歌词", command=self._search_lyrics_for_local, state=tk.DISABLED)
        self.search_lyrics_btn.pack(side=tk.LEFT, padx=5)
        
        # 字体颜色按钮
        self.font_color_btn = ttk.Button(lyric_control_frame, text="🎨 字体颜色", command=self._show_color_picker)
        self.font_color_btn.pack(side=tk.LEFT, padx=5)
        
        self.lyric_page_label = ttk.Label(lyric_control_frame, text="", foreground="gray")
        self.lyric_page_label.pack(side=tk.LEFT, expand=True)
        
        self.save_lyrics_btn = ttk.Button(lyric_control_frame, text="💾 保存歌词", command=self._save_lyrics_to_local, state=tk.DISABLED)
        self.save_lyrics_btn.pack(side=tk.LEFT, padx=5)
        
        self.delete_lyrics_btn = ttk.Button(lyric_control_frame, text="🗑 删除歌词", command=self._delete_local_lyrics, state=tk.DISABLED)
        self.delete_lyrics_btn.pack(side=tk.LEFT, padx=5)
        
        # 歌词区域（使用Treeview，与左侧歌曲列表结构完全一致）
        self.lyric_inner = ttk.Frame(self._right_frame)
        self.lyric_inner.pack(fill=tk.BOTH, expand=True, pady=5)
        
        lyric_scroll = ttk.Scrollbar(self.lyric_inner)
        lyric_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 使用Treeview显示歌词，与歌曲列表样式一致
        self.lyric_tree = ttk.Treeview(self.lyric_inner, columns=("lyric",), selectmode="none",
                                        yscrollcommand=lyric_scroll.set, show="tree")
        self.lyric_tree.column("#0", width=400, minwidth=300, anchor="center")
        self.lyric_tree.heading("#0", text="歌词", anchor="center")
        self.lyric_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        lyric_scroll.config(command=self.lyric_tree.yview)
        
        # 设置样式
        style = ttk.Style()
        style.configure("Free.TLabel", background="#e8f5e9", foreground="#000000")  # 淡绿色
        style.configure("Preview.TLabel", background="#f5f5f5", foreground="#999999")  # 淡灰色
        
        # 设置行高（加大一倍）
        style.configure("Treeview", rowheight=40, font=("Microsoft YaHei", 11))
        style.configure("Treeview.Heading", font=("Microsoft YaHei", 10))
        
        # 绑定单击和双击事件
        self.song_tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.song_tree.bind("<Double-Button-1>", self._on_tree_double_click)
        
        # 底部控制区域
        bottom_frame = ttk.Frame(self.root, padding=(10, 5, 10, 5))
        bottom_frame.pack(fill=tk.X, side=tk.BOTTOM)
        
        # 控制按钮
        control_frame = ttk.Frame(bottom_frame)
        control_frame.pack(fill=tk.X, pady=(0, 5))
        
        self.play_btn = ttk.Button(control_frame, text="▶ 播放", command=self._toggle_play_pause)
        self.play_btn.pack(side=tk.LEFT, padx=5)
        
        self.stop_btn = ttk.Button(control_frame, text="⏹ 停止", command=self._stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=5)
        
        self.download_btn = ttk.Button(control_frame, text="💾 下载MP3", command=self._download_current_song, state=tk.DISABLED)
        self.download_btn.pack(side=tk.LEFT, padx=5)
        
        self.local_btn = ttk.Button(control_frame, text="📁 本地歌曲", command=self._load_local_songs)
        self.local_btn.pack(side=tk.LEFT, padx=5)
        
        self.import_btn = ttk.Button(control_frame, text="➕ 导入本地", command=self._import_local_songs)
        self.import_btn.pack(side=tk.LEFT, padx=5)
        
        self.delete_btn = ttk.Button(control_frame, text="🗑 删除", command=self._delete_selected_song, state=tk.DISABLED)
        self.delete_btn.pack(side=tk.LEFT, padx=5)
        
        # 进度条和时间
        progress_frame = ttk.Frame(bottom_frame)
        progress_frame.pack(fill=tk.X, pady=(0, 5))
        
        self.time_label = tk.StringVar(value="00:00 / 00:00")
        ttk.Label(progress_frame, textvariable=self.time_label, width=18).pack(side=tk.LEFT, padx=(0, 5))
        
        # 使用Canvas绘制进度条，更明显
        self.progress_canvas = tk.Canvas(progress_frame, height=12, bg="#e0e0e0", highlightthickness=1, highlightbackground="#cccccc")
        self.progress_canvas.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        self.progress_canvas.bind("<Button-1>", self._on_progress_click)
        self.progress_canvas.bind("<B1-Motion>", self._on_progress_drag)
        self.progress_value = 0.0  # 进度值 0-1
        
        # 状态栏（最底部）
        self.status_var = tk.StringVar(value="就绪")
        status_frame = tk.Frame(self.root, bg="#2d2d2d" if self.current_theme == "dark" else "#f0f0f0")
        status_frame.pack(fill=tk.X, side=tk.BOTTOM)
        
        self._status_bar_widget = tk.Label(status_frame, textvariable=self.status_var, 
                              font=("Microsoft YaHei", 10), 
                              bg="#2d2d2d" if self.current_theme == "dark" else "#f0f0f0", 
                              fg="white" if self.current_theme == "dark" else "black", 
                              anchor=tk.W, padx=15, pady=8)
        self._status_bar_widget.pack(fill=tk.X)
        
        # 浮动歌词窗口（初始隐藏）
        self.floating_lyric_window = None
        self.floating_lyric_label = None
        self.floating_dragging = False
        self.floating_drag_start_x = 0
        self.floating_drag_start_y = 0
        # 注意：不要在这里设置 floating_lyric_pos = None，因为 _load_config 已经加载了保存的位置
        if not hasattr(self, 'floating_lyric_pos'):
            self.floating_lyric_pos = None
        
        # 绑定全局热键（Ctrl+F10/F11/F12，即使窗口隐藏也能响应）
        self._setup_global_hotkeys()
    
    def _setup_global_hotkeys(self):
        """设置全局热键"""
        try:
            # 使用Ctrl+数字键，避免与Windows冲突
            keyboard.add_hotkey("ctrl+f7", self._on_f7)
            keyboard.add_hotkey("ctrl+f8", self._on_f8)
            keyboard.add_hotkey("ctrl+f10", self._on_f10)
            keyboard.add_hotkey("ctrl+f11", self._on_f11)
            keyboard.add_hotkey("ctrl+f12", self._on_f12)
            print("全局热键已注册: Ctrl+F7(上一首)/F8(下一首)/F10(停止隐藏)/F11(显示)/F12(浮动歌词)")
        except Exception as e:
            print(f"注册全局热键失败: {e}")
        
    def _center_window(self, window, width, height):
        """将窗口居中显示在主界面正中间"""
        # 先设置尺寸，再更新布局计算
        window.geometry(f"{width}x{height}")
        window.update_idletasks()
        
        # 获取主窗口位置和尺寸
        self.root.update_idletasks()
        root_x = self.root.winfo_x()
        root_y = self.root.winfo_y()
        root_w = self.root.winfo_width()
        root_h = self.root.winfo_height()
        
        # 获取弹窗实际尺寸（可能比设定值大，包含标题栏等）
        win_w = window.winfo_width()
        win_h = window.winfo_height()
        
        # 计算居中坐标
        x = root_x + (root_w - win_w) // 2
        y = root_y + (root_h - win_h) // 2
        
        # 确保不超出屏幕左上角
        x = max(0, x)
        y = max(0, y)
        
        window.geometry(f"+{x}+{y}")

    def _show_custom_dialog(self, title, message, dialog_type="info"):
        """显示自定义居中弹窗，替代 messagebox
        dialog_type: info, warning, error, confirm
        返回: confirm 类型返回 True/False，其他返回 None
        """
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()
        
        # 先隐藏窗口，计算好位置后再显示
        dialog.withdraw()
        
        # 设置图标颜色
        if dialog_type == "error":
            icon_color = "#f44336"
            icon_text = "✖"
        elif dialog_type == "warning":
            icon_color = "#ff9800"
            icon_text = "⚠"
        elif dialog_type == "confirm":
            icon_color = "#ff9800"
            icon_text = "?"
        else:
            icon_color = "#4CAF50"
            icon_text = "✓"
        
        # 主框架
        main_frame = tk.Frame(dialog, padx=20, pady=20)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # 图标和消息横向排列
        content_frame = tk.Frame(main_frame)
        content_frame.pack(fill=tk.X, expand=True)
        
        icon_label = tk.Label(content_frame, text=icon_text, font=("Microsoft YaHei", 24), 
                              fg=icon_color, width=3)
        icon_label.pack(side=tk.LEFT, padx=(0, 10))
        
        msg_label = tk.Label(content_frame, text=message, font=("Microsoft YaHei", 10), 
                             wraplength=300, justify=tk.LEFT)
        msg_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        
        # 按钮区域
        btn_frame = tk.Frame(main_frame)
        btn_frame.pack(fill=tk.X, pady=(15, 0))
        
        result = [None]
        
        def on_ok():
            result[0] = True if dialog_type == "confirm" else None
            dialog.destroy()
        
        def on_cancel():
            result[0] = False
            dialog.destroy()
        
        if dialog_type == "confirm":
            ok_btn = tk.Button(btn_frame, text="确定", command=on_ok, width=10,
                               font=("Microsoft YaHei", 9))
            ok_btn.pack(side=tk.RIGHT, padx=5)
            cancel_btn = tk.Button(btn_frame, text="取消", command=on_cancel, width=10,
                                   font=("Microsoft YaHei", 9))
            cancel_btn.pack(side=tk.RIGHT, padx=5)
        else:
            ok_btn = tk.Button(btn_frame, text="确定", command=on_ok, width=10,
                               font=("Microsoft YaHei", 9))
            ok_btn.pack(side=tk.RIGHT)
        
        # 强制更新布局以获取准确尺寸
        dialog.update_idletasks()
        
        # 计算居中位置
        self.root.update_idletasks()
        root_x = self.root.winfo_x()
        root_y = self.root.winfo_y()
        root_w = self.root.winfo_width()
        root_h = self.root.winfo_height()
        
        win_w = dialog.winfo_width()
        win_h = dialog.winfo_height()
        
        x = root_x + (root_w - win_w) // 2
        y = root_y + (root_h - win_h) // 2
        x = max(0, x)
        y = max(0, y)
        
        # 设置位置并显示
        dialog.geometry(f"+{x}+{y}")
        dialog.deiconify()
        
        # 绑定回车键和ESC键
        dialog.bind("<Return>", lambda e: on_ok())
        if dialog_type == "confirm":
            dialog.bind("<Escape>", lambda e: on_cancel())
        else:
            dialog.bind("<Escape>", lambda e: on_ok())
        
        # 等待窗口关闭
        self.root.wait_window(dialog)
        return result[0]

    def _show_history(self):
        """显示搜索历史"""
        if not self.search_history:
            messagebox.showinfo("提示", "暂无搜索历史")
            return
        
        # 弹出历史窗口
        history_window = tk.Toplevel(self.root)
        history_window.title("搜索历史")
        history_window.geometry("300x400")
        
        listbox = tk.Listbox(history_window, font=("Microsoft YaHei", 10))
        listbox.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        for keyword in self.search_history:
            listbox.insert(tk.END, keyword)
            
        def on_select(event):
            selection = listbox.curselection()
            if selection:
                keyword = listbox.get(selection[0])
                self.search_var.set(keyword)
                self._search()
                history_window.destroy()
                
        listbox.bind("<Double-Button-1>", on_select)
        
        # 所有控件创建完成后再居中
        self._center_window(history_window, 300, 400)
        
    def _show_trending(self):
        """显示最新流行歌曲（通过API搜索免费歌曲）"""
        self.status_var.set("正在搜索免费流行歌曲...")
        self.result_title_var.set("最新流行歌曲")
        self.current_keyword_var.set("")
        self.current_page = 0
        
        # 使用后台线程搜索免费歌曲
        threading.Thread(target=self._search_free_songs, kwargs={"page": 0}, daemon=True).start()
   
    def _next_page(self):
        """下一页"""
        title = self.result_title_var.get()
        
        # 本地歌曲分页
        if "本地歌曲" in title and hasattr(self, 'all_local_songs'):
            total_pages = self._get_local_total_pages()
            if self.current_page < total_pages - 1:
                self.current_page += 1
                self._show_local_page(self.current_page)
            return
        
        self.current_page += 1
        self._update_page_display()
        
        # 根据当前显示的类型重新加载
        if "免费音乐" not in title:
            threading.Thread(target=self._search_free_songs, 
                           kwargs={"page": self.current_page, "title": title}, 
                           daemon=True).start()
    
    def _prev_page(self):
        """上一页"""
        title = self.result_title_var.get()
        
        # 本地歌曲分页
        if "本地歌曲" in title and hasattr(self, 'all_local_songs'):
            if self.current_page > 0:
                self.current_page -= 1
                self._show_local_page(self.current_page)
            return
        
        if self.current_page > 0:
            self.current_page -= 1
            self._update_page_display()
            
            # 根据当前显示的类型重新加载
            if "免费音乐" not in title:
                threading.Thread(target=self._search_free_songs, 
                               kwargs={"page": self.current_page, "title": title}, 
                               daemon=True).start()
    
    def _update_page_display(self):
        """更新页码显示"""
        self.page_label.config(text=f"第 {self.current_page + 1} 页")
        self.prev_btn.config(state=tk.NORMAL if self.current_page > 0 else tk.DISABLED)
    
    def _fetch_free_music(self):
        """从多个免费音乐源获取歌曲列表"""
        try:
            import requests
            
            song_list = []
            
            # 方案1：使用酷狗音乐API（稳定）
            try:
                print("尝试酷狗音乐API...")
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://www.kugou.com/",
                }
                
                # 酷狗音乐热歌榜
                kugou_url = "https://mobileservice.kugou.com/api/v3/rank/song"
                params = {
                    "rankid": "8888",  # 热歌榜
                    "pagesize": "30",
                    "page": "1",
                    "plat": "0"
                }
                
                response = requests.get(kugou_url, params=params, headers=headers, timeout=10)
                print(f"酷狗API响应状态: {response.status_code}")
                
                if response.status_code == 200:
                    data = response.json()
                    print(f"酷狗API返回码: {data.get('status')}")
                    
                    if data.get("status") == 1 and data.get("data"):
                        songs = data["data"].get("info", [])
                        print(f"酷狗API歌曲数量: {len(songs)}")
                        
                        for song in songs[:30]:
                            name = song.get("songname", "")
                            artist = song.get("singername", "")
                            duration = int(song.get("duration", 0))
                            mins = duration // 60
                            secs = duration % 60
                            duration_text = f" ({mins}:{secs:02d})" if mins > 0 else ""
                            display_text = f"[免费] {name} - {artist}{duration_text}"
                            
                            song_list.append({
                                "name": name,
                                "artist": artist,
                                "id": song.get("hash"),
                                "duration": duration,
                                "display": display_text,
                                "is_preview": False,
                                "source": "kugou"
                            })
                        print(f"[OK] 酷狗音乐获取到 {len(song_list)} 首歌曲")
                    else:
                        print(f"[WARN] 酷狗API返回异常: status={data.get('status')}")
            except Exception as e:
                print(f"酷狗音乐API失败: {e}")
                import traceback
                traceback.print_exc()
            
            print(f"最终歌曲列表数量: {len(song_list)}")
            
            # 方案2：如果咪咕失败，使用网易云热歌榜
            if not song_list:
                print("咪咕获取失败，尝试网易云热歌榜...")
                self._search_free_songs(title="免费音乐 - 热门歌曲")
                return
            
            # 更新UI
            print(f"准备更新UI，歌曲数量: {len(song_list[:30])}")
            self.root.after(0, lambda sl=song_list[:30]: self._display_search_results(sl, "免费音乐 - 热门歌曲"))
            self.root.after(0, lambda: self.status_var.set(f"已获取 {len(song_list[:30])} 首歌曲"))
            
        except Exception as e:
            print(f"获取免费音乐失败: {e}")
            import traceback
            traceback.print_exc()
            self.root.after(0, lambda: self.status_var.set("获取失败，切换到网易云"))
            self._search_free_songs()
        
    def _search_lyrics(self, song_name, artist_name, song_id=None):
        """搜索歌词"""
        self.root.after(0, lambda: self._update_lyric_display("正在搜索歌词..."))
        
        threading.Thread(target=self._fetch_lyrics, args=(song_name, artist_name, song_id), daemon=True).start()
        
    def _fetch_lyrics(self, song_name, artist_name, song_id=None):
        """获取歌词 - 优化搜索策略，支持多种歌手-歌名格式"""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://music.163.com/",
                "Content-Type": "application/x-www-form-urlencoded"
            }
            
            # 策略1：如果有song_id，直接获取
            if song_id:
                lrc = self._try_get_lyric_by_id(song_id, headers)
                if lrc:
                    self.current_lrc = lrc
                    lyrics = self._parse_lyrics(lrc)
                    self.root.after(0, lambda l=lyrics: self._update_lyric_display(l))
                    return
            
            # 清理歌名，去除Cover、翻唱等后缀
            clean_song_name = self._clean_song_name(song_name)
            clean_artist = artist_name.strip() if artist_name else ""
            
            # 构建搜索查询列表，支持不同的歌手-歌名顺序
            search_queries = []
            
            if clean_song_name and clean_artist:
                # 格式1: 歌名 歌手 (歌名在前)
                search_queries.append((f"{clean_song_name} {clean_artist}", clean_song_name, clean_artist))
                # 格式2: 歌手 歌名 (歌手在前)
                search_queries.append((f"{clean_artist} {clean_song_name}", clean_song_name, clean_artist))
                # 格式3: 歌名,歌手 (逗号分隔)
                search_queries.append((f"{clean_song_name},{clean_artist}", clean_song_name, clean_artist))
                # 格式4: 歌手-歌名 (短横线分隔)
                search_queries.append((f"{clean_artist}-{clean_song_name}", clean_song_name, clean_artist))
                # 格式5: 歌名-歌手 (短横线分隔)
                search_queries.append((f"{clean_song_name}-{clean_artist}", clean_song_name, clean_artist))
            
            # 格式6: 只有歌名（歌手信息在歌名中）
            if clean_song_name:
                # 尝试从歌名中提取可能的歌手信息
                extracted_artist, extracted_song = self._extract_artist_from_song_name(clean_song_name)
                if extracted_artist and extracted_song:
                    search_queries.append((f"{extracted_song} {extracted_artist}", extracted_song, extracted_artist))
                    search_queries.append((f"{extracted_artist} {extracted_song}", extracted_song, extracted_artist))
            
            # 如果有歌手，也尝试搜索
            if clean_artist and not clean_song_name:
                search_queries.append((clean_artist, None, None))
            
            # 依次尝试各种搜索查询
            for query, target_song, target_artist in search_queries:
                lrc = self._search_and_get_lyric_exact_match(
                    query, target_song, target_artist, headers
                )
                if lrc:
                    self.current_lrc = lrc
                    lyrics = self._parse_lyrics(lrc)
                    self.root.after(0, lambda l=lyrics: self._update_lyric_display(l))
                    return
            
            # 仅用歌名搜索
            if clean_song_name:
                lrc = self._search_and_get_lyric_exact_match(
                    clean_song_name, clean_song_name, None, headers
                )
                if lrc:
                    self.current_lrc = lrc
                    lyrics = self._parse_lyrics(lrc)
                    self.root.after(0, lambda l=lyrics: self._update_lyric_display(l))
                    return
            
            # 用原始歌名搜索
            if song_name:
                lrc = self._search_and_get_lyric_exact_match(
                    song_name, song_name, None, headers
                )
                if lrc:
                    self.current_lrc = lrc
                    lyrics = self._parse_lyrics(lrc)
                    self.root.after(0, lambda l=lyrics: self._update_lyric_display(l))
                    return
            
            # 所有策略都失败
            self.root.after(0, lambda: self._update_lyric_display("暂无歌词"))
        except Exception as e:
            print(f"获取歌词失败: {e}")
            self.root.after(0, lambda: self._update_lyric_display("歌词获取失败"))
    
    def _extract_artist_from_song_name(self, song_name):
        """从歌名中提取可能的歌手信息（如果歌名本身包含歌手）"""
        import re
        
        # 常见的分隔符
        patterns = [
            r'^(.*?)\s*[-–—]\s*(.*)$',  # 歌手-歌名 或 歌名-歌手
            r'^(.*?)【(.*)】$',  # 歌手【歌名】
            r'^(.*?)\[(.*)\]$',  # 歌手[歌名]
            r'^(.*?)\s*\(\s*(.*)\s*\)$',  # 歌手(歌名)
        ]
        
        for pattern in patterns:
            match = re.match(pattern, song_name)
            if match:
                part1 = match.group(1).strip()
                part2 = match.group(2).strip()
                if len(part1) > 1 and len(part2) > 1:
                    return part1, part2
        
        return None, None
    
    def _clean_song_name(self, song_name):
        """清理歌名，去除Cover、翻唱、伴奏等后缀"""
        import re
        # 去除 (Cover xxx)、(翻唱 xxx)、(伴奏) 等
        clean = re.sub(r'\s*[\(（]\s*(Cover|翻唱|伴奏|Live|Remix|Version|Version\.|Acoustic|Instrumental|DJ)[^）)]*[\)）]', '', song_name, flags=re.IGNORECASE)
        # 去除 - xxx 后缀
        clean = re.sub(r'\s*[-–—]\s*(Cover|翻唱|伴奏|Live|Remix).*$', '', clean, flags=re.IGNORECASE)
        return clean.strip()
    
    def _try_get_lyric_by_id(self, song_id, headers):
        """通过歌曲ID获取歌词"""
        try:
            lyric_url = f"https://music.163.com/api/song/lyric?id={song_id}&lv=1&kv=1&tv=-1"
            lyric_response = requests.get(lyric_url, headers=headers, timeout=10)
            lyric_data = lyric_response.json()
            
            if lyric_data.get("code") == 200:
                lrc = lyric_data.get("lrc", {}).get("lyric", "")
                if lrc and lrc.strip():
                    return lrc
        except:
            pass
        return None
    
    def _search_and_get_lyric_exact_match(self, query, target_song_name, target_artist_name, headers, limit=10):
        """搜索歌曲并精准匹配，优先返回歌名和歌手都匹配的结果"""
        try:
            search_url = "https://music.163.com/api/search/get/"
            data = {
                "s": query,
                "type": 1,
                "limit": limit,
                "offset": 0
            }
            
            response = requests.post(search_url, data=data, headers=headers, timeout=10)
            result = response.json()
            
            if result.get("code") == 200 and result.get("result") and result["result"].get("songs"):
                songs = result["result"]["songs"]
                
                exact_matches = []
                fallback_matches = []
                
                for song in songs:
                    sid = song["id"]
                    song_name = song.get("name", "")
                    artists = song.get("artists", [])
                    artist_names = [a.get("name", "") for a in artists] if artists else []
                    
                    # 检查是否匹配
                    song_match = self._is_name_match(song_name, target_song_name)
                    artist_match = False
                    if target_artist_name and artist_names:
                        artist_match = any(self._is_name_match(a, target_artist_name) for a in artist_names)
                    
                    if song_match and artist_match:
                        # 歌名和歌手都匹配，优先
                        lrc = self._try_get_lyric_by_id(sid, headers)
                        if lrc:
                            exact_matches.append(lrc)
                    elif song_match:
                        # 仅歌名匹配，作为备选
                        lrc = self._try_get_lyric_by_id(sid, headers)
                        if lrc:
                            fallback_matches.append(lrc)
                
                # 优先返回精准匹配的结果
                if exact_matches:
                    return exact_matches[0]
                # 其次返回歌名匹配的结果
                if fallback_matches:
                    return fallback_matches[0]
        except:
            pass
        return None
    
    def _is_name_match(self, name1, name2):
        """判断两个名称是否匹配（忽略大小写和空格）"""
        if not name1 or not name2:
            return False
        return name1.strip().lower() == name2.strip().lower()
            
    def _parse_lyrics(self, lrc_text):
        """解析LRC格式歌词，支持嵌套时间标签格式"""
        import re
        lyrics = []
        pattern = r'\[(\d{2}):(\d{2})\.(\d{2,3})\]'
        
        for line in lrc_text.split('\n'):
            time_matches = list(re.finditer(pattern, line))
            if not time_matches:
                continue
            
            last_match = time_matches[-1]
            text = line[last_match.end():].strip()
            if not text:
                continue
            
            for m in time_matches:
                minutes = int(m.group(1))
                seconds = int(m.group(2))
                time_seconds = minutes * 60 + seconds
                lyrics.append((time_seconds, text))
        
        if not lyrics:
            lines = [l.strip() for l in lrc_text.split('\n') if l.strip()]
            if not lines:
                return []
            result = []
            for line in lines:
                if len(line) <= 30:
                    result.append((-1, line))
                else:
                    phrases = re.split(r'(\s+)', line)
                    current = ""
                    for phrase in phrases:
                        if len(current) + len(phrase) <= 30:
                            current += phrase
                        else:
                            if current.strip():
                                result.append((-1, current.strip()))
                            current = phrase
                    if current.strip():
                        result.append((-1, current.strip()))
            return result
        
        lyrics.sort(key=lambda x: x[0])
        return lyrics
        
    def _update_lyric_display(self, lyrics):
        """更新歌词显示"""
        for item in self.lyric_tree.get_children():
            self.lyric_tree.delete(item)
        
        self.current_lyrics = []
        self.current_lyric_index = -1
        
        if isinstance(lyrics, str):
            self.lyric_tree.insert("", tk.END, text=lyrics, tags=("normal",))
        elif isinstance(lyrics, list):
            self.current_lyrics = lyrics
            for time_sec, text in lyrics:
                self.lyric_tree.insert("", tk.END, text=text, tags=("normal",))
        
        if self.current_theme == "dark":
            self.lyric_tree.tag_configure("normal", foreground="#ffffff", anchor="center", font=("Microsoft YaHei", 11))
            self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color, anchor="center", font=("Microsoft YaHei", 15, "bold"))
        else:
            self.lyric_tree.tag_configure("normal", foreground="#333333", anchor="center", font=("Microsoft YaHei", 11))
            self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color, anchor="center", font=("Microsoft YaHei", 15, "bold"))
        
        self.lyric_tree.yview_moveto(0)
        
    def _search_free_songs(self, title="最新流行歌曲", page=0):
        """搜索免费的可播放歌曲（多源聚合，支持自动切换）"""
        import random
        
        # 扩展搜索关键词列表
        keywords = [
            "热门歌曲", "抖音热门", "中文热歌", "流行歌曲",
            "经典老歌", "影视金曲", "民谣", "摇滚",
            "情歌", "伤感歌曲", "励志歌曲", "古风歌曲"
        ]
        
        # 根据页码选择不同的关键词组合
        start_idx = (page * 5) % len(keywords)
        selected_keywords = keywords[start_idx:start_idx + 5]
        
        # 定义多个搜索源（按优先级排序）
        sources = [
            {"name": "网易云音乐", "func": self._search_163_music},
            {"name": "百度音乐", "func": self._search_baidu_music},
            {"name": "QQ音乐", "func": self._search_qq_music},
        ]
        
        song_list = []
        errors = []
        
        for source in sources:
            try:
                print(f"尝试使用 {source['name']} 搜索...")
                result = source["func"](selected_keywords, page)
                if result and len(result) > 0:
                    song_list = result[:30]
                    print(f"{source['name']} 搜索成功，获取 {len(song_list)} 首")
                    break
                else:
                    errors.append(f"{source['name']} 无结果")
                    print(f"{source['name']} 无结果，尝试下一个源")
            except Exception as e:
                errors.append(f"{source['name']}: {str(e)[:50]}")
                print(f"{source['name']} 失败: {e}")
                continue
        
        # 如果所有源都失败
        if not song_list:
            # 打印详细错误信息
            print("=" * 50)
            print("搜索失败详情:")
            for e in errors:
                print(f"  - {e}")
            print("=" * 50)
            self.root.after(0, lambda: self.status_var.set("搜索失败，请检查网络或稍后重试"))
            self.root.after(0, lambda: self._display_search_results([], title))
            return
        
        # 在主线程更新UI
        self.root.after(0, lambda: self._display_search_results(song_list, title))
        self.root.after(0, self._update_page_display)
        self.root.after(0, lambda: self.status_var.set(f"搜索到 {len(song_list)} 首歌曲"))
    
    def _search_163_music(self, keywords, page):
        """网易云音乐搜索"""
        all_songs = []
        seen_ids = set()
        
        for keyword in keywords:
            if len(all_songs) >= 30:
                break
            try:
                search_url = "https://music.163.com/api/search/get/"
                offset = page * 20
                data = {
                    "s": keyword,
                    "type": 1,
                    "limit": 20,
                    "offset": offset
                }
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://music.163.com/",
                    "Content-Type": "application/x-www-form-urlencoded"
                }
                
                response = requests.post(search_url, data=data, headers=headers, timeout=10)
                result = response.json()
                
                if result.get("code") == 200 and result.get("result") and result["result"].get("songs"):
                    for song in result["result"]["songs"]:
                        song_id = song["id"]
                        if song_id in seen_ids:
                            continue
                        seen_ids.add(song_id)
                        
                        song_name = song.get("name", "")
                        artist_name = song["artists"][0]["name"] if song.get("artists") else "未知"
                        duration_ms = song.get("duration", 0)
                        
                        if duration_ms < 30000 or duration_ms > 600000:
                            continue
                        
                        duration_sec = duration_ms // 1000
                        mins = duration_sec // 60
                        secs = duration_sec % 60
                        duration_text = f" ({mins}:{secs:02d})"
                        
                        display_text = f"{song_name} - {artist_name}{duration_text}"
                        
                        all_songs.append({
                            "name": song_name,
                            "artist": artist_name,
                            "id": song_id,
                            "display": display_text,
                            "is_preview": False,
                            "duration": duration_sec,
                            "source": "netease"
                        })
            except Exception as e:
                print(f"网易云搜索 '{keyword}' 失败: {e}")
                continue
        
        return all_songs
    
    def _search_baidu_music(self, keywords, page):
        """百度音乐搜索"""
        all_songs = []
        seen_ids = set()
        
        for keyword in keywords:
            if len(all_songs) >= 30:
                break
            try:
                search_url = "https://musicmini.baidu.com/app/search"
                params = {
                    "q": keyword,
                    "p": page + 1,
                    "s": 1,
                    "qtype": 1,
                    "new": 1
                }
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://musicmini.baidu.com/"
                }
                
                response = requests.get(search_url, params=params, headers=headers, timeout=10)
                if response.status_code == 200:
                    try:
                        result = response.json()
                        song_list = result.get("data", {}).get("list", [])
                        
                        for song in song_list:
                            song_id = song.get("songid", "")
                            if not song_id or song_id in seen_ids:
                                continue
                            seen_ids.add(song_id)
                            
                            song_name = song.get("songname", "").replace("<em>", "").replace("</em>", "")
                            artist_name = song.get("artistname", "")
                            album_name = song.get("albumname", "")
                            duration = song.get("duration", 0)
                            
                            # 百度返回的duration是秒
                            if duration < 30 or duration > 600:
                                continue
                            
                            mins = duration // 60
                            secs = duration % 60
                            duration_text = f" ({mins}:{secs:02d})"
                            
                            display_text = f"{song_name} - {artist_name}{duration_text}"
                            
                            all_songs.append({
                                "name": song_name,
                                "artist": artist_name,
                                "id": song_id,
                                "display": display_text,
                                "is_preview": False,
                                "duration": duration,
                                "source": "baidu",
                                "album": album_name
                            })
                    except:
                        pass
            except Exception as e:
                print(f"百度音乐搜索 '{keyword}' 失败: {e}")
                continue
        
        return all_songs
    
    def _search_qq_music(self, keywords, page):
        """QQ音乐搜索（通过第三方接口）"""
        all_songs = []
        seen_ids = set()
        
        for keyword in keywords:
            if len(all_songs) >= 30:
                break
            try:
                # 使用QQ音乐搜索接口
                search_url = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
                params = {
                    "w": keyword,
                    "p": page + 1,
                    "n": 20,
                    "cr": 1,
                    "g_tk": 5381,
                    "loginUin": 0,
                    "format": "json",
                    "inCharset": "utf8",
                    "outCharset": "utf8"
                }
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://y.qq.com/"
                }
                
                response = requests.get(search_url, params=params, headers=headers, timeout=10)
                if response.status_code == 200:
                    try:
                        result = response.json()
                        song_list = result.get("data", {}).get("song", {}).get("list", [])
                        
                        for song in song_list:
                            song_id = song.get("songmid", "")
                            if not song_id or song_id in seen_ids:
                                continue
                            seen_ids.add(song_id)
                            
                            song_name = song.get("songname", "")
                            singer_list = song.get("singer", [])
                            artist_name = singer_list[0].get("name", "未知") if singer_list else "未知"
                            duration = song.get("interval", 0)  # 秒
                            
                            if duration < 30 or duration > 600:
                                continue
                            
                            mins = duration // 60
                            secs = duration % 60
                            duration_text = f" ({mins}:{secs:02d})"
                            
                            display_text = f"{song_name} - {artist_name}{duration_text}"
                            
                            all_songs.append({
                                "name": song_name,
                                "artist": artist_name,
                                "id": song_id,
                                "display": display_text,
                                "is_preview": False,
                                "duration": duration,
                                "source": "qq"
                            })
                    except:
                        pass
            except Exception as e:
                print(f"QQ音乐搜索 '{keyword}' 失败: {e}")
                continue
        
        return all_songs
        
    def _verify_song_ids(self, song_list):
        """验证并更新歌曲ID"""
        verified = 0
        for i, song in enumerate(song_list):
            try:
                # 搜索歌曲获取准确ID
                search_url = "https://music.163.com/api/search/get/"
                data = {
                    "s": song["name"],
                    "type": 1,
                    "limit": 1,
                    "offset": 0
                }
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://music.163.com/",
                    "Content-Type": "application/x-www-form-urlencoded"
                }
                
                response = requests.post(search_url, data=data, headers=headers, timeout=5)
                result = response.json()
                
                if result.get("code") == 200 and result.get("result") and result["result"].get("songs"):
                    matched_song = result["result"]["songs"][0]
                    # 检查是否匹配（歌曲名相似）
                    if song["name"] in matched_song["name"] or matched_song["name"] in song["name"]:
                        song["id"] = matched_song["id"]
                        song["name"] = matched_song["name"]
                        if matched_song.get("artists"):
                            song["artist"] = matched_song["artists"][0]["name"]
                        verified += 1
            except:
                continue
        
        # 更新显示
        self.root.after(0, lambda: self._display_search_results(song_list, "最新流行歌曲"))
        
    def _search_trending_songs(self, keywords):
        """搜索热门歌曲"""
        song_list = []
        
        for keyword in keywords:
            try:
                # 搜索歌曲
                search_url = "https://music.163.com/api/search/get/"
                data = {
                    "s": keyword,
                    "type": 1,
                    "limit": 1,
                    "offset": 0
                }
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://music.163.com/",
                    "Content-Type": "application/x-www-form-urlencoded"
                }
                
                response = requests.post(search_url, data=data, headers=headers, timeout=10)
                result = response.json()
                
                if result.get("code") == 200 and result.get("result") and result["result"].get("songs"):
                    song = result["result"]["songs"][0]
                    song_id = song["id"]
                    song_name = song["name"]
                    artist_name = song["artists"][0]["name"] if song.get("artists") else "未知"
                    
                    # 获取时长
                    duration_ms = song.get("duration", 0)
                    duration_sec = duration_ms // 1000
                    mins = duration_sec // 60
                    secs = duration_sec % 60
                    
                    if mins > 0:
                        duration_text = f" ({mins}:{secs:02d})"
                    else:
                        duration_text = ""
                    
                    display_text = f"{song_name} - {artist_name}{duration_text}"
                    
                    # 判断是否为试听
                    is_preview = False
                    
                    song_list.append({
                        "name": song_name,
                        "artist": artist_name,
                        "id": song_id,
                        "display": display_text,
                        "is_preview": is_preview,
                        "duration": duration_sec
                    })
            except Exception as e:
                print(f"搜索 {keyword} 失败: {e}")
                continue
        
        # 在主线程更新UI
        self.root.after(0, lambda: self._display_search_results(song_list, "最新流行歌曲"))
        
    def _load_trending_durations(self, trending_songs, song_list):
        """获取流行歌曲时长"""
        for i, song in enumerate(trending_songs):
            duration_ms = self._get_song_duration(song["id"])
            duration_sec = duration_ms // 1000
            mins = duration_sec // 60
            secs = duration_sec % 60
            
            if mins > 0:
                duration_text = f" ({mins}:{secs:02d})"
            else:
                duration_text = ""
            
            song_list[i]["display"] = f"{song['name']} - {song['artist']}{duration_text}"
        
        # 在主线程更新UI
        self.root.after(0, lambda: self._update_trending_display(song_list))
        
    def _get_song_duration(self, song_id):
        """获取歌曲时长（毫秒）"""
        try:
            url = f"https://music.163.com/api/song/detail/?id={song_id}&ids=[{song_id}]"
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://music.163.com/"
            }
            response = requests.get(url, headers=headers, timeout=5)
            data = response.json()
            if data.get("code") == 200 and data.get("songs"):
                return data["songs"][0].get("duration", 0)
        except:
            pass
        return 0
        
    def _update_trending_display(self, song_list):
        """更新流行歌曲显示（带时长）"""
        self.delete_btn.config(state=tk.DISABLED)
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview
        for song in song_list:
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        if self.current_theme == "dark":
            self.song_tree.tag_configure("free", background="#2e4a2e", foreground="#81c784")
            self.song_tree.tag_configure("preview", background="#3d3d3d", foreground="#9e9e9e")
        else:
            self.song_tree.tag_configure("free", background="#e8f5e9", foreground="#2e7d32")
            self.song_tree.tag_configure("preview", background="#f5f5f5", foreground="#9e9e9e")
        
    def _display_search_results(self, song_list, title="搜索结果"):
        """显示搜索结果列表"""
        self.songs = song_list
        self.auto_play_index = 0
        self.delete_btn.config(state=tk.DISABLED)
        
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview
        for song in song_list:
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        if self.current_theme == "dark":
            self.song_tree.tag_configure("free", background="#2e4a2e", foreground="#81c784")
            self.song_tree.tag_configure("preview", background="#3d3d3d", foreground="#9e9e9e")
        else:
            self.song_tree.tag_configure("free", background="#e8f5e9", foreground="#2e7d32")
            self.song_tree.tag_configure("preview", background="#f5f5f5", foreground="#9e9e9e")
        
        self.status_var.set(f"已加载 {len(song_list)} 首歌曲")
    
    def _update_song_display(self):
        """更新当前歌曲列表的显示（标记试听歌曲）"""
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview
        for song in self.songs:
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        if self.current_theme == "dark":
            self.song_tree.tag_configure("free", background="#2e4a2e", foreground="#81c784")
            self.song_tree.tag_configure("preview", background="#3d3d3d", foreground="#9e9e9e")
        else:
            self.song_tree.tag_configure("free", background="#e8f5e9", foreground="#2e7d32")
            self.song_tree.tag_configure("preview", background="#f5f5f5", foreground="#9e9e9e")
            
    def _toggle_theme(self):
        """切换主题"""
        new_theme = "dark" if self.current_theme == "light" else "light"
        self._apply_theme(new_theme)
        self.theme_var.set("🌙" if new_theme == "dark" else "☀️")
        self._save_config()
            
    def _update_history_display(self):
        """更新历史显示（现在通过按钮打开）"""
        pass
            
    def _add_to_history(self, keyword):
        """添加搜索历史"""
        if keyword and keyword not in self.search_history:
            self.search_history.insert(0, keyword)
            # 最多保留50条历史
            if len(self.search_history) > 50:
                self.search_history.pop()
            # 更新显示
            self._update_history_display()
                
    def _on_progress_click(self, event):
        """点击进度条跳转"""
        if self.music_duration > 0 and self.current_song:
            width = self.progress_canvas.winfo_width()
            if width > 0:
                ratio = event.x / width
                seek_time = ratio * self.music_duration
                
                try:
                    self._stop_progress_update()
                    
                    if hasattr(self, 'current_temp_file') and self.current_temp_file and os.path.exists(self.current_temp_file):
                        self.is_playing = True
                        self.is_paused = False
                        pygame.mixer.music.stop()
                        pygame.mixer.music.unload()
                        pygame.mixer.music.load(self.current_temp_file)
                        pygame.mixer.music.play(start=seek_time)
                    elif self.current_sound:
                        self.current_sound.stop()
                        self.current_sound.play()
                    else:
                        return
                    
                    self.play_start_time = time_module.time() - seek_time
                    
                    self.progress_value = seek_time / self.music_duration
                    self._update_progress_bar()
                    
                    current_mins = int(seek_time) // 60
                    current_secs = int(seek_time) % 60
                    total_mins = int(self.music_duration) // 60
                    total_secs = int(self.music_duration) % 60
                    self.time_label.set(f"{current_mins:02d}:{current_secs:02d} / {total_mins:02d}:{total_secs:02d}")
                    
                    self.root.after(100, self._start_progress_update)
                    self._update_lyric_tracking(seek_time)
                except Exception as e:
                    print(f"跳转失败: {e}")
                    import traceback
                    traceback.print_exc()
                    
    def _on_progress_drag(self, event):
        """拖动进度条"""
        self._on_progress_click(event)
        
    def _update_progress_bar(self):
        """更新进度条显示"""
        self.progress_canvas.delete("all")
        width = self.progress_canvas.winfo_width()
        height = self.progress_canvas.winfo_height()
        
        if width > 0 and height > 0:
            # 绘制进度
            progress_width = width * self.progress_value
            fill_color = "#4CAF50" if self.current_theme == "light" else "#66BB6A"
            self.progress_canvas.create_rectangle(0, 0, progress_width, height, fill=fill_color, outline="")
        
    def _update_progress(self):
        """更新进度条和歌词跟踪"""
        if self.is_playing and self.music_duration > 0:
            try:
                current_pos = self._get_current_time()
                
                if current_pos <= self.music_duration:
                    self.progress_value = current_pos / self.music_duration
                    
                    current_min = int(current_pos) // 60
                    current_sec = int(current_pos) % 60
                    total_min = int(self.music_duration) // 60
                    total_sec = int(self.music_duration) % 60
                    self.time_label.set(f"{current_min:02d}:{current_sec:02d} / {total_min:02d}:{total_sec:02d}")
                    
                    self._update_progress_bar()
                    self._update_lyric_tracking(current_pos)
                    
                    self.progress_update_id = self.root.after(100, self._update_progress)
                else:
                    self.progress_value = 1.0
                    self._update_progress_bar()
            except:
                pass
                
    def _start_progress_update(self):
        """开始更新进度"""
        self._update_progress()
        
    def _stop_progress_update(self):
        """停止更新进度"""
        if self.progress_update_id:
            self.root.after_cancel(self.progress_update_id)
            self.progress_update_id = None
            
    def _reset_progress(self):
        """重置进度条"""
        self.progress_value = 0.0
        self.time_label.set("00:00 / 00:00")
        self.music_duration = 0
        self._update_progress_bar()
        
    def _search(self):
        keyword = self.search_var.get().strip()
        if not keyword:
            messagebox.showwarning("提示", "请输入搜索关键词")
            return
        
        # 检查缓存
        if keyword in self.search_results:
            self._display_results(keyword, self.search_results[keyword])
            return
        
        self.status_var.set(f"正在搜索: {keyword}...")
        self.search_btn.config(state=tk.DISABLED)
        
        # 在后台线程中搜索
        threading.Thread(target=self._do_search, args=(keyword,), daemon=True).start()
        
    def _display_results(self, keyword, songs):
        """显示搜索结果"""
        self.songs = songs
        self.delete_btn.config(state=tk.DISABLED)
        
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview，设置不同颜色标签
        for i, song in enumerate(songs):
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        if self.current_theme == "dark":
            self.song_tree.tag_configure("free", background="#2e4a2e", foreground="#81c784")  # 暗绿
            self.song_tree.tag_configure("preview", background="#3d3d3d", foreground="#9e9e9e")  # 暗灰
        else:
            self.song_tree.tag_configure("free", background="#e8f5e9", foreground="#2e7d32")  # 淡绿色
            self.song_tree.tag_configure("preview", background="#f5f5f5", foreground="#9e9e9e")  # 淡灰色
        
        self.auto_play_index = 0
        self.current_keyword_var.set(f"搜索: {keyword}")
        self.status_var.set(f"找到 {len(songs)} 首歌曲")
        
    def _do_search(self, keyword):
        search_url = "https://music.163.com/api/search/get/web"
        params = {
            "s": keyword,
            "type": 1,
            "offset": 0,
            "total": "true",
            "limit": 20
        }
        
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/"
        }
        
        try:
            response = requests.get(search_url, params=params, headers=headers, timeout=10)
            data = response.json()
            
            if data.get("code") == 200 and data.get("result"):
                songs = data["result"].get("songs", [])
                
                if not songs:
                    self.root.after(0, lambda: self.status_var.set("未找到相关歌曲"))
                    return
                
                # 构建歌曲列表
                song_list = []
                for song in songs:
                    name = song.get("name", "未知")
                    artists = ", ".join([a.get("name", "未知") for a in song.get("artists", [])])
                    duration_ms = song.get("duration", 0)
                    duration_sec = duration_ms // 1000
                    mins = duration_sec // 60
                    secs = duration_sec % 60
                    
                    # 检查歌曲权限：fee=1(VIP), fee=8(无版权/试听)
                    fee = song.get("fee", 0)
                    is_preview = fee in [1, 8]  # VIP或无版权可能只能试听
                    preview_tag = " [试听]" if is_preview else ""
                    
                    display_text = f"{name} - {artists} ({mins}:{secs:02d}){preview_tag}"
                    
                    song_list.append({
                        "name": name,
                        "artist": artists,
                        "id": song.get("id"),
                        "display": display_text,
                        "is_preview": is_preview,
                        "duration": duration_sec
                    })
                
                # 缓存搜索结果
                self.search_results[keyword] = song_list
                
                # 添加到历史
                self.root.after(0, lambda: self._add_to_history(keyword))
                
                # 显示结果
                self.root.after(0, lambda: self._display_results(keyword, song_list))
            else:
                self.root.after(0, lambda: self.status_var.set("搜索失败"))
                
        except Exception as e:
            error_msg = f"搜索错误: {e}"
            self.root.after(0, lambda msg=error_msg: self.status_var.set(msg))
        finally:
            self.root.after(0, lambda: self.search_btn.config(state=tk.NORMAL))
            
    def _on_tree_select(self, event):
        """单击歌曲时，将歌名显示到搜索栏"""
        selection = self.song_tree.selection()
        if selection:
            item_id = selection[0]
            index = int(self.song_tree.index(item_id))
            if 0 <= index < len(self.songs):
                song = self.songs[index]
                self.search_var.set(song["name"])
                self.status_var.set(f"已选择: {song['name']} - {song['artist']}")
                if song.get("source") == "local":
                    self.delete_btn.config(state=tk.NORMAL)
                else:
                    self.delete_btn.config(state=tk.DISABLED)
    
    def _on_tree_double_click(self, event):
        """双击Treeview歌曲播放"""
        selection = self.song_tree.selection()
        if selection:
            item_id = selection[0]
            index = int(self.song_tree.index(item_id))
            self._play_song(index)
            
    def _on_double_click(self, event):
        """双击歌曲播放（兼容旧方法）"""
        selection = self.song_tree.selection()
        if selection:
            item_id = selection[0]
            index = int(self.song_tree.index(item_id))
            self._play_song(index)
            
    def _toggle_play_pause(self):
        """切换播放/暂停"""
        if self.is_paused and self.current_song:
            # 从暂停恢复
            self._resume()
        elif self.is_playing:
            # 正在播放，切换到暂停
            self._pause()
        else:
            # 没有播放，正常播放
            self._play_selected_or_auto()
    
    def _pause(self):
        """暂停播放"""
        if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
            # 记录暂停时的已播放时间
            self.paused_position = self._get_current_time()
            pygame.mixer.music.pause()
            self.is_paused = True
            # 不要设置is_playing=False，保持播放状态
            self.play_btn.config(text="▶ 继续播放")
            self.status_var.set(f"⏸ 已暂停: {self.current_song['name']} - {self.current_song['artist']}")
            self._stop_progress_update()
    
    def _resume(self):
        """恢复播放"""
        if pygame.mixer.get_init() and self.is_paused:
            pygame.mixer.music.unpause()
            self.is_paused = False
            self.is_playing = True
            # 重新计算播放开始时间，考虑暂停期间的时间
            self.play_start_time = time_module.time() - self.paused_position
            self.play_btn.config(text="⏸ 暂停")
            song_name = f"{self.current_song['name']} - {self.current_song['artist']}"
            self.status_var.set(f"▶️ 正在播放: {song_name}")
            self.root.after(100, self._start_progress_update)
            
    def _play_selected_or_auto(self):
        selection = self.song_tree.selection()
        
        if selection:
            # 有选中项，播放选中的
            item_id = selection[0]
            index = int(self.song_tree.index(item_id))
            self._play_song(index)
        else:
            # 没有选中，自动按顺序播放
            if self.songs:
                self._play_song(self.auto_play_index)
            else:
                messagebox.showinfo("提示", "请先搜索歌曲")
                
    def _play_song(self, index):
        if index < 0 or index >= len(self.songs):
            messagebox.showinfo("提示", "没有更多歌曲了")
            return
        
        song = self.songs[index]
        
        # 更新歌名栏选中状态
        self._update_song_tree_selection(index)
        
        if song.get("source") == "local":
            self._play_local_song(index)
            return
        
        # 先停止当前播放
        self.stop_flag = True
        self._stop_progress_update()
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
        self._reset_progress()
        self.is_playing = False
        
        # 等待短暂时间让后台线程退出
        import time
        time.sleep(0.2)
        
        # 重置进度条
        self._reset_progress()
        
        self.current_song = song
        self.auto_play_index = index
        
        # 重置停止标志，在新线程中播放
        self.stop_flag = False
        threading.Thread(target=self._do_play, args=(song,), daemon=True).start()
        
    def _search_netease_id(self, song_name, artist_name=""):
        """通过歌名和歌手在网易云搜索歌曲，返回歌曲ID"""
        try:
            keyword = f"{song_name} {artist_name}".strip() if artist_name else song_name
            search_url = "https://music.163.com/api/search/get/web"
            params = {
                "s": keyword,
                "type": 1,
                "offset": 0,
                "limit": 5
            }
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://music.163.com/"
            }
            response = requests.get(search_url, params=params, headers=headers, timeout=10)
            data = response.json()
            if data.get("code") == 200 and data.get("result"):
                songs = data["result"].get("songs", [])
                if songs:
                    target_artist = artist_name.lower().replace(" ", "")
                    for s in songs:
                        song_artists = "".join([a.get("name", "").lower() for a in s.get("artists", [])])
                        if not target_artist or target_artist in song_artists:
                            return s.get("id")
                    return songs[0].get("id")
        except Exception as e:
            print(f"网易云搜索歌曲ID失败: {e}")
        return None

    def _get_music_url(self, song_id):
        """获取音乐播放URL（支持多源，生成器模式）"""
        song = self.current_song if hasattr(self, 'current_song') and self.current_song else None
        source = song.get("source", "netease") if song else "netease"
        
        # 收集所有可能的播放URL
        urls = []
        
        # 1. 根据来源使用特定API
        if source == "kugou":
            url = self._get_kugou_url(song_id)
            if url:
                urls.append(url)
        
        elif source == "baidu":
            url = self._get_baidu_url(song_id, song)
            if url:
                urls.append(url)
        
        elif source == "qq":
            url = self._get_qq_url(song_id, song)
            if url:
                urls.append(url)
        
        # 2. 对于非网易云来源，如果主平台失败，通过歌名在网易云搜索作为跨平台备选
        if source not in ("netease", "local", "") and song and not urls:
            print(f"主平台播放链接获取失败，尝试网易云跨平台搜索...")
            netease_id = self._search_netease_id(
                song.get("name", ""), 
                song.get("artist", "")
            )
            if netease_id:
                print(f"网易云搜索到歌曲ID: {netease_id}")
                netease_urls = self._get_netease_urls(netease_id)
                urls.extend(netease_urls)
        
        # 3. 仅当来源是netease或无来源时，直接使用网易云API作为备选
        if source in ("netease", "local", ""):
            netease_urls = self._get_netease_urls(song_id)
            urls.extend(netease_urls)
        
        # 逐个yield返回，供调用方依次尝试
        for url in urls:
            print(f"尝试播放URL: {url[:80]}...")
            yield url
    
    def _get_kugou_url(self, song_id):
        """获取酷狗音乐播放链接"""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://www.kugou.com/",
            }
            play_url = "https://wwwapi.kugou.com/yy/index.php"
            params = {
                "r": "play/getdata",
                "hash": song_id,
                "dfid": "",
                "appid": "1014",
                "mid": "",
                "_": str(int(time_module.time() * 1000))
            }
            
            response = requests.get(play_url, params=params, headers=headers, timeout=15)
            if response.status_code == 200:
                data = response.json()
                if data.get("status") == 1 and data.get("data"):
                    music_url = data["data"].get("play_url")
                    if music_url and music_url.startswith("http"):
                        print(f"[OK] 酷狗音乐获取到播放链接")
                        return music_url
        except Exception as e:
            print(f"酷狗音乐获取播放链接失败: {e}")
        return None
    
    def _get_baidu_url(self, song_id, song_info):
        """获取百度音乐播放链接"""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://musicmini.baidu.com/"
            }
            # 百度音乐播放链接API
            play_url = f"https://musicmini.baidu.com/app/download"
            params = {
                "songid": song_id,
                "songname": song_info.get("name", ""),
                "artistname": song_info.get("artist", "")
            }
            
            response = requests.get(play_url, params=params, headers=headers, timeout=10, allow_redirects=True)
            final_url = response.url
            
            # 检查是否是音频URL
            if final_url and ('.mp3' in final_url or '.m4a' in final_url or 'audio' in response.headers.get('Content-Type', '')):
                print(f"[OK] 百度音乐获取到播放链接")
                return final_url
        except Exception as e:
            print(f"百度音乐获取播放链接失败: {e}")
        return None
    
    def _get_qq_url(self, song_id, song_info):
        """获取QQ音乐播放链接"""
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://y.qq.com/"
            }
            # QQ音乐播放链接API
            play_url = "https://u.y.qq.com/cgi-bin/musicu.fcg"
            params = {
                "req": f'{{"code": "0x1", "method": "GetSongFile", "module": "vkey.GetVkeyServer", "param": {"/singer/mid": "{song_id}", "/songmid": "{song_id}", "guid": "10000", "songtype": "0", "uin": "0", "loginflag": "1", "platform": "20"}}}'
            }
            
            response = requests.get(play_url, params=params, headers=headers, timeout=10)
            if response.status_code == 200:
                data = response.json()
                midurlinfo = data.get("req", {}).get("data", {}).get("midurlinfo", [])
                sip = data.get("req", {}).get("data", {}).get("sip", [])
                
                if midurlinfo and sip:
                    purl = midurlinfo[0].get("purl", "")
                    if purl:
                        music_url = sip[0] + purl
                        print(f"[OK] QQ音乐获取到播放链接")
                        return music_url
        except Exception as e:
            print(f"QQ音乐获取播放链接失败: {e}")
        return None
    
    def _get_netease_urls(self, song_id):
        """获取网易云音乐所有可能的播放链接"""
        urls = []
        
        # 第一类：返回JSON格式的API
        json_apis = [
            f"https://api.injahow.cn/meting/?server=netease&type=song&id={song_id}",
            f"https://api.injahow.cn/meting/?server=netease&type=song&id={song_id}&br=320k",
            f"https://api.injahow.cn/meting/?server=netease&type=song&id={song_id}&format=mp3",
            f"https://api.paugram.com/netease/?id={song_id}",
        ]
        
        # 第二类：直接返回MP3文件的API
        direct_mp3_apis = [
            f"https://music.163.com/song/media/outer/url?id={song_id}.mp3",
            f"https://music.163.com/song/media/outer/url?id={song_id}",
        ]
        
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/"
        }
        
        # 先尝试JSON API，获取真实URL
        for api_url in json_apis:
            try:
                response = requests.get(api_url, headers=headers, timeout=15)
                content_type = response.headers.get('Content-Type', '')
                
                if 'application/json' in content_type or response.text.strip().startswith('{') or response.text.strip().startswith('['):
                    data = response.json()
                    
                    if isinstance(data, list) and len(data) > 0:
                        music_url = data[0].get("url")
                        if music_url and music_url.startswith("http"):
                            urls.append(music_url)
                            print(f"从 {api_url[:50]} 获取到URL")
                            
                    elif isinstance(data, dict):
                        if "url" in data and data["url"]:
                            urls.append(data["url"])
                            print(f"从 {api_url[:50]} 获取到URL")
                        elif "data" in data and isinstance(data["data"], dict):
                            music_url = data["data"].get("url")
                            if music_url and music_url.startswith("http"):
                                urls.append(music_url)
                                print(f"从 {api_url[:50]} 获取到URL")
            except Exception as e:
                print(f"API {api_url[:50]} 失败: {str(e)[:30]}")
                continue
        
        # 直接添加outer URL作为备选（让调用方直接测试）
        for api_url in direct_mp3_apis:
            urls.append(api_url)
        
        return urls

    def _download_and_check(self, music_url, temp_file, expected_duration):
        try:
            # 删除旧文件（如果存在且被占用，尝试强制删除）
            if os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except PermissionError:
                    # 如果无法删除，使用临时文件名
                    import time
                    temp_file = temp_file.replace("temp_music.mp3", f"temp_music_{int(time.time())}.mp3")
            
            print(f"正在下载: {music_url[:50]}...")
            resp = requests.get(music_url, timeout=60, stream=True)
            resp.raise_for_status()
            
            # 检查Content-Type
            content_type = resp.headers.get('Content-Type', '').lower()
            content_length = int(resp.headers.get('Content-Length', 0))
            
            # 如果是HTML而不是音频，直接跳过
            if 'text/html' in content_type and content_length < 1000:
                print(f"跳过: 返回的是HTML页面而不是音频")
                return None, temp_file, False
            
            downloaded_size = 0
            with open(temp_file, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if self.stop_flag:
                        f.close()
                        return None, temp_file
                    if chunk:
                        f.write(chunk)
                        downloaded_size += len(chunk)
            
            if self.stop_flag:
                return None, temp_file
            
            print(f"下载完成: {downloaded_size} bytes")
            
            # 检查文件大小，如果太小可能是错误响应
            if downloaded_size < 10000:
                print(f"文件太小({downloaded_size} bytes)，可能是错误响应")
                return None, temp_file
            
            # 检查文件头是否是MP3
            with open(temp_file, "rb") as f:
                header = f.read(3)
                if not (header.startswith(b'ID3') or header.startswith(b'\xff\xfb') or header.startswith(b'\xff\xf3')):
                    print(f"不是有效的MP3文件，文件头: {header[:10]}")
                    return None, temp_file, False
            
            # 现在才停止当前播放，准备加载新文件
            # 注意：不要quit，只需要stop即可
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
            
            # 确保mixer已初始化
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=4096)
            
            temp_sound = pygame.mixer.Sound(temp_file)
            actual_duration = temp_sound.get_length()
            temp_sound = None
            
            print(f"音频时长: {actual_duration:.1f}s, 期望: {expected_duration/1000:.1f}s")
            
            # 检测是否是试听版本（实际时长 < 期望时长的50%，或实际时长 < 60秒）
            is_preview = False
            if expected_duration > 1000 and actual_duration < expected_duration * 0.5:
                print(f"检测到试听版本: 实际{actual_duration:.1f}s < 期望{expected_duration/1000:.1f}s")
                is_preview = True
            elif actual_duration < 60:
                print(f"检测到试听版本: 实际{actual_duration:.1f}s < 60秒")
                is_preview = True
            
            return actual_duration, temp_file, is_preview
        except Exception as e:
            print(f"下载检查失败: {e}")
            return None, temp_file, False

    def _do_play(self, song):
        song_name = f"{song['name']} - {song['artist']}"
        self.root.after(0, lambda: self.status_var.set(f"🎵 正在获取播放链接: {song_name}"))
        self.root.after(0, lambda: self.play_btn.config(state=tk.NORMAL))
        self.root.after(0, lambda: self.stop_btn.config(state=tk.NORMAL))
        self.root.after(0, lambda: self.search_var.set(song["name"]))
        
        expected_duration = song.get("duration", 0)
        current_song_name = song_name
        temp_file = os.path.join(APP_DIR, "temp_music.mp3")
        
        music_url = None
        actual_duration = None
        final_temp_file = temp_file
        is_preview = False
        
        for url_candidate in self._get_music_url(song["id"]):
            if self.stop_flag:
                self._cleanup(temp_file)
                self.root.after(0, lambda: self.play_btn.config(state=tk.NORMAL))
                return
            
            self.root.after(0, lambda sn=current_song_name: self.status_var.set(f"⬇️ 正在尝试下载: {sn}"))
            
            result, final_temp_file, is_preview = self._download_and_check(url_candidate, temp_file, expected_duration)
            
            if result is not None:
                music_url = url_candidate
                actual_duration = result
                break
            else:
                self.root.after(0, lambda: self.status_var.set("🔄 尝试备用API..."))
                continue
        
        if not music_url or actual_duration is None:
            self.root.after(0, lambda: self.status_var.set("❌ 无法获取完整播放链接，可能为VIP受限歌曲"))
            self.root.after(0, lambda: self.play_btn.config(state=tk.NORMAL))
            return
        
        # 如果是试听版本，更新歌曲显示
        if is_preview:
            song["is_preview"] = True
            self.root.after(0, lambda: self._update_song_display())
        
        try:
            self.root.after(0, lambda sn=current_song_name: self.status_var.set(f"🎧 正在加载: {sn}"))
            
            if pygame.mixer.get_init():
                pygame.mixer.quit()
            
            pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=4096)
            
            # 使用 pygame.mixer.music 代替 Sound，支持跳转功能
            print(f"加载音频文件: {final_temp_file}")
            pygame.mixer.music.load(final_temp_file)
            print(f"音频加载成功")
            
            # 保存当前临时文件路径，供下载使用
            self.current_temp_file = final_temp_file
            
            # 获取音频时长
            import mutagen
            try:
                audio = mutagen.File(final_temp_file)
                self.music_duration = audio.info.length
                print(f"使用mutagen获取时长: {self.music_duration:.1f}s")
            except Exception as e:
                print(f"mutagen获取时长失败: {e}")
                # 如果mutagen不可用，使用pygame Sound获取时长
                try:
                    temp_sound = pygame.mixer.Sound(final_temp_file)
                    self.music_duration = temp_sound.get_length()
                    temp_sound = None
                    print(f"使用pygame获取时长: {self.music_duration:.1f}s")
                except Exception as e2:
                    print(f"pygame获取时长也失败: {e2}")
                    # 最后的备用方案
                    self.music_duration = actual_duration if actual_duration else 180
                    print(f"使用下载检测时的时长: {self.music_duration:.1f}s")
            
            self.play_start_time = time_module.time()
            print(f"播放开始时间: {self.play_start_time}, 音乐时长: {self.music_duration}s")
            
            self.root.after(0, lambda sn=current_song_name: self.status_var.set(f"▶️ 正在播放: {sn}"))
            self.root.after(0, lambda: setattr(self, "is_playing", True))
            self.root.after(0, lambda: setattr(self, "is_paused", False))
            self.root.after(0, lambda: self.play_btn.config(text="⏸ 暂停", state=tk.NORMAL))
            self.root.after(0, lambda: self.download_btn.config(state=tk.NORMAL))
            
            pygame.mixer.music.play()
            print("已调用 pygame.mixer.music.play()")
            
            self.root.after(100, self._start_progress_update)
            self.root.after(200, lambda: self._search_lyrics(song["name"], song["artist"], song.get("id")))
            
            # 等待播放完成
            playback_completed = False
            while True:
                # 如果暂停了，等待直到恢复
                if self.is_paused:
                    time_module.sleep(0.2)
                    continue
                
                # 检查是否停止
                if self.stop_flag:
                    pygame.mixer.music.stop()
                    self.root.after(0, lambda: self.status_var.set("⏹ 已停止"))
                    break
                
                # 使用pygame的实际播放位置
                if pygame.mixer.get_init():
                    current_pos = pygame.mixer.music.get_pos() / 1000.0
                    # get_pos()返回-1表示播放已停止或暂停
                    if current_pos < 0:
                        # 检查是否是暂停
                        if self.is_paused:
                            time_module.sleep(0.1)
                            continue
                        else:
                            # 真正停止了或播放完成了，等待一会儿确认
                            time_module.sleep(0.5)
                            # 再次检查
                            if self.is_paused:
                                continue
                            elif self.stop_flag:
                                pygame.mixer.music.stop()
                                self.root.after(0, lambda: self.status_var.set("⏹ 已停止"))
                                break
                            else:
                                # 播放完成了
                                playback_completed = True
                                break
                    elif current_pos >= self.music_duration:
                        print(f"播放完成: current_pos={current_pos}s >= duration={self.music_duration}s")
                        playback_completed = True
                        break
                time_module.sleep(0.05)  # 50ms检查一次
            
            # 根据播放状态执行相应操作
            if playback_completed and not self.is_paused and not self.stop_flag:
                self.root.after(0, lambda: self.status_var.set("✅ 播放完成"))
                self.auto_play_index += 1
                if self.auto_play_index < len(self.songs):
                    self.root.after(1000, lambda: self._play_song(self.auto_play_index))
                else:
                    self.root.after(0, lambda: self.status_var.set("🎉 所有歌曲播放完成"))
                        
        except Exception as e:
            error_msg = f"播放失败: {e}"
            self.root.after(0, lambda msg=error_msg: self.status_var.set(msg))
        
        finally:
            self.root.after(0, lambda: setattr(self, "is_playing", False))
            self.root.after(0, lambda: setattr(self, "is_paused", False))
            self.root.after(0, lambda: self.play_btn.config(text="▶ 播放", state=tk.NORMAL))
            self.root.after(100, lambda f=final_temp_file: self._cleanup(f))
            
    def _update_lyric_tracking(self, current_pos):
        """跟踪当前播放位置并高亮对应歌词（二分查找优化）"""
        if not self.current_lyrics:
            return
        
        # 无时间标签的歌词（time_sec为-1），不做时间追踪
        if self.current_lyrics[0][0] < 0:
            return
        
        import bisect
        
        lyric_times = [t for t, _ in self.current_lyrics]
        new_index = bisect.bisect_right(lyric_times, current_pos) - 1
        if new_index < 0:
            new_index = 0
        
        if new_index != self.current_lyric_index:
            self.current_lyric_index = new_index
            items = self.lyric_tree.get_children()
            for i, item in enumerate(items):
                if i == new_index:
                    self.lyric_tree.item(item, tags=("playing",))
                else:
                    self.lyric_tree.item(item, tags=("normal",))
            
            total_items = len(items)
            if total_items > 0:
                visible_rows = 10
                half_visible = visible_rows // 2
                
                if new_index < half_visible:
                    scroll_pos = 0
                elif new_index > total_items - half_visible:
                    scroll_pos = 1.0
                else:
                    scroll_pos = (new_index - half_visible) / total_items
                
                self.lyric_tree.yview_moveto(scroll_pos)
    
    def _on_f7(self, event=None):
        """Ctrl+F7: 播放上一首"""
        self._play_previous()
        return "break"
    
    def _on_f8(self, event=None):
        """Ctrl+F8: 播放下一首"""
        self._play_next()
        return "break"
    
    def _play_previous(self):
        """播放上一首"""
        if not self.songs:
            self.status_var.set("没有可播放的歌曲")
            return
        
        if self.auto_play_index > 0:
            self.auto_play_index -= 1
        else:
            self.auto_play_index = len(self.songs) - 1
        
        # 更新歌名栏选中状态
        self._update_song_tree_selection(self.auto_play_index)
        
        self.status_var.set(f"⏮ 上一首: {self.songs[self.auto_play_index].get('name', '')}")
        self._play_song(self.auto_play_index)
    
    def _play_next(self):
        """播放下一首"""
        if not self.songs:
            self.status_var.set("没有可播放的歌曲")
            return
        
        if self.auto_play_index < len(self.songs) - 1:
            self.auto_play_index += 1
        else:
            self.auto_play_index = 0
        
        # 更新歌名栏选中状态
        self._update_song_tree_selection(self.auto_play_index)
        
        self.status_var.set(f"⏭ 下一首: {self.songs[self.auto_play_index].get('name', '')}")
        self._play_song(self.auto_play_index)
    
    def _update_song_tree_selection(self, index):
        """更新歌名栏的选中状态"""
        if not hasattr(self, 'song_tree') or not self.song_tree:
            return
        
        children = self.song_tree.get_children()
        if 0 <= index < len(children):
            item_id = children[index]
            self.song_tree.selection_set(item_id)
            self.song_tree.see(item_id)
            # 触发选择事件更新搜索栏等
            self._on_tree_select(None)
        
    def _on_f10(self, event=None):
        """Ctrl+F10: 停止播放并隐藏界面"""
        self._stop()
        self.root.withdraw()
        # 隐藏浮动窗口
        if self.floating_lyric_window:
            self.floating_lyric_window.withdraw()
        return "break"
    
    def _on_f11(self, event=None):
        """Ctrl+F11: 显示界面"""
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        # 主界面显示后，隐藏浮动窗口
        if self.floating_lyric_window:
            self.floating_lyric_window.withdraw()
        return "break"
    
    def _on_f12(self, event=None):
        """Ctrl+F12: 隐藏界面，只显示浮动歌词栏"""
        self.root.withdraw()
        # 如果浮动窗口存在但被隐藏，显示它并更新位置
        if self.floating_lyric_window:
            self.floating_lyric_window.deiconify()
            # 更新到保存的位置
            if self.floating_lyric_pos and "x" in self.floating_lyric_pos and "y" in self.floating_lyric_pos:
                try:
                    screen_width = self.floating_lyric_window.winfo_screenwidth()
                    screen_height = self.floating_lyric_window.winfo_screenheight()
                    # 先更新一下窗口尺寸信息
                    self.floating_lyric_window.update_idletasks()
                    width = self.floating_lyric_window.winfo_width()
                    height = self.floating_lyric_window.winfo_height()
                    x = max(0, min(self.floating_lyric_pos["x"], screen_width - width))
                    y = max(0, min(self.floating_lyric_pos["y"], screen_height - height))
                    print(f"恢复浮动窗口位置: {x}, {y}")
                    self.floating_lyric_window.geometry(f"+{x}+{y}")
                except Exception as e:
                    print(f"恢复浮动窗口位置失败: {e}")
            self._update_floating_lyric()
        else:
            # 如果浮动窗口不存在，创建它
            self._show_floating_lyric()
        return "break"
    
    def _show_floating_lyric(self):
        """显示浮动歌词窗口"""
        if self.floating_lyric_window is None:
            self.floating_lyric_window = tk.Toplevel()
            self.floating_lyric_window.overrideredirect(True)  # 无边框
            self.floating_lyric_window.attributes("-topmost", True)  # 置顶
            self.floating_lyric_window.attributes("-transparentcolor", "#1a1a1a")  # 设置透明色
            self.floating_lyric_window.attributes("-alpha", 0.9)  # 半透明
            
            # 设置窗口大小和位置
            screen_width = self.floating_lyric_window.winfo_screenwidth()
            screen_height = self.floating_lyric_window.winfo_screenheight()
            width = 600
            height = 50
            
            # 使用保存的位置，否则使用默认位置（屏幕顶部中间）
            if self.floating_lyric_pos and "x" in self.floating_lyric_pos and "y" in self.floating_lyric_pos:
                x = self.floating_lyric_pos["x"]
                y = self.floating_lyric_pos["y"]
                # 确保位置在屏幕范围内
                x = max(0, min(x, screen_width - width))
                y = max(0, min(y, screen_height - height))
            else:
                x = (screen_width - width) // 2
                y = 20
            
            self.floating_lyric_window.geometry(f"{width}x{height}+{x}+{y}")
            
            # 创建歌词标签，无边框，只显示文本
            self.floating_lyric_label = tk.Label(
                self.floating_lyric_window,
                text="正在播放...",
                font=("Microsoft YaHei", 16, "bold"),
                fg=self._current_playing_color,
                bg="#1a1a1a",
                anchor=tk.CENTER,
                relief=tk.FLAT,
                bd=0
            )
            self.floating_lyric_label.pack(fill=tk.BOTH, expand=True)
            
            # 绑定拖动事件
            self.floating_lyric_window.bind("<Button-1>", self._on_floating_drag_start)
            self.floating_lyric_window.bind("<B1-Motion>", self._on_floating_drag)
            self.floating_lyric_window.bind("<ButtonRelease-1>", self._on_floating_drag_end)
            self.floating_lyric_label.bind("<Button-1>", self._on_floating_drag_start)
            self.floating_lyric_label.bind("<B1-Motion>", self._on_floating_drag)
            self.floating_lyric_label.bind("<ButtonRelease-1>", self._on_floating_drag_end)
            
            # 双击关闭
            self.floating_lyric_window.bind("<Double-Button-1>", self._on_floating_close)
            self.floating_lyric_label.bind("<Double-Button-1>", self._on_floating_close)
        
        # 确保颜色同步
        if self.floating_lyric_label and self.floating_lyric_label.winfo_exists():
            self.floating_lyric_label.config(fg=self._current_playing_color)
        
        # 更新歌词内容
        if self.current_lyrics:
            current_time = self._get_current_time()
            current_lyric_text = self._get_current_lyric_text(current_time)
            if current_lyric_text:
                self.floating_lyric_label.config(text=current_lyric_text)
            elif self.current_song:
                self.floating_lyric_label.config(text=f"{self.current_song['name']} - {self.current_song['artist']}")
        elif self.current_song:
            self.floating_lyric_label.config(text=f"{self.current_song['name']} - {self.current_song['artist']}")
        
        self.floating_lyric_window.after(500, self._update_floating_lyric)
    
    def _update_floating_lyric(self):
        """更新浮动歌词"""
        if self.floating_lyric_window and self.floating_lyric_label:
            if self.current_lyrics:
                current_time = self._get_current_time()
                current_lyric_text = self._get_current_lyric_text(current_time)
                if current_lyric_text:
                    self.floating_lyric_label.config(text=current_lyric_text)
            self.floating_lyric_window.after(500, self._update_floating_lyric)
    
    def _get_current_time(self):
        """获取当前播放时间（秒），基于play_start_time计算（支持跳转）"""
        return (time_module.time() - self.play_start_time)
    
    def _get_current_lyric_text(self, current_time):
        """获取当前时间的歌词"""
        if not self.current_lyrics:
            return ""
        
        for i, (time_sec, text) in enumerate(self.current_lyrics):
            if i + 1 < len(self.current_lyrics):
                next_time = self.current_lyrics[i + 1][0]
                if time_sec <= current_time < next_time:
                    return text
            else:
                if time_sec <= current_time:
                    return text
        return ""
    
    def _on_floating_drag_start(self, event):
        """开始拖动浮动窗口"""
        self.floating_dragging = True
        # 记录鼠标相对于窗口左上角的偏移
        self.floating_drag_start_x = event.x
        self.floating_drag_start_y = event.y
    
    def _on_floating_drag(self, event):
        """拖动浮动窗口"""
        if self.floating_dragging and self.floating_lyric_window:
            # 获取鼠标在屏幕上的绝对位置
            root_x = self.floating_lyric_window.winfo_pointerx()
            root_y = self.floating_lyric_window.winfo_pointery()
            
            # 计算窗口新位置（减去鼠标在窗口内的偏移）
            x = root_x - self.floating_drag_start_x
            y = root_y - self.floating_drag_start_y
            
            self.floating_lyric_window.geometry(f"+{x}+{y}")
            # 保存位置到配置
            self.floating_lyric_pos = {"x": x, "y": y}
            self._save_config()
    
    def _on_floating_drag_end(self, event):
        """结束拖动"""
        self.floating_dragging = False
    
    def _on_floating_close(self, event=None):
        """关闭浮动窗口并显示主界面"""
        if self.floating_lyric_window:
            self.floating_lyric_window.destroy()
            self.floating_lyric_window = None
            self.floating_lyric_label = None
        self._on_f11()
    
    def _download_current_song(self):
        """下载当前播放的歌曲到以歌曲名命名的子目录"""
        if not self.current_song:
            messagebox.showwarning("提示", "没有正在播放的歌曲")
            return
        
        song = self.current_song
        download_root = os.path.join(APP_DIR, "download")
        os.makedirs(download_root, exist_ok=True)
        
        safe_name = f"{song['name']} - {song['artist']}"
        for char in ['\\', '/', ':', '*', '?', '"', '<', '>', '|']:
            safe_name = safe_name.replace(char, '_')
        safe_name = safe_name.strip()
        if not safe_name:
            safe_name = "unknown"
        
        song_dir = os.path.join(download_root, safe_name)
        os.makedirs(song_dir, exist_ok=True)
        
        # 使用当前播放的临时文件路径
        temp_file = self.current_temp_file or os.path.join(APP_DIR, "temp_music.mp3")
        
        # 根据临时文件的扩展名决定保存的文件类型
        file_ext = os.path.splitext(temp_file)[1].lower()
        if file_ext == '.wav':
            audio_path = os.path.join(song_dir, f"{safe_name}.wav")
            audio_key = "local_wav"
        else:  # mp3
            audio_path = os.path.join(song_dir, f"{safe_name}.mp3")
            audio_key = "local_mp3"
        
        if not os.path.exists(temp_file):
            messagebox.showerror("错误", "临时音乐文件不存在，无法下载")
            return
        
        self.status_var.set(f"正在下载: {safe_name}...")
        self.root.update()
        
        try:
            import shutil
            shutil.copy2(temp_file, audio_path)
        except Exception as e:
            messagebox.showerror("错误", f"保存音频失败: {e}")
            self.status_var.set("下载失败")
            return
        
        lrc_path = os.path.join(song_dir, f"{safe_name}.lrc")
        try:
            with open(lrc_path, "w", encoding="utf-8") as f:
                if self.current_lrc:
                    f.write(self.current_lrc)
                elif self.current_lyrics:
                    for time_sec, text in self.current_lyrics:
                        minutes = int(time_sec) // 60
                        seconds = int(time_sec) % 60
                        millis = int((time_sec - int(time_sec)) * 1000)
                        f.write(f"[{minutes:02d}:{seconds:02d}.{millis:03d}]{text}\n")
        except Exception as e:
            messagebox.showerror("错误", f"保存歌词失败: {e}")
            self.status_var.set("下载失败")
            return
        
        meta_path = os.path.join(song_dir, f"{safe_name}.json")
        metadata = {
            "name": song["name"],
            "artist": song["artist"],
            "id": song["id"],
            "duration": song.get("duration", 0),
            audio_key: f"{safe_name}{file_ext}",
            "local_lrc": f"{safe_name}.lrc",
            "dir_name": safe_name
        }
        try:
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(metadata, f, ensure_ascii=False, indent=2)
        except Exception as e:
            messagebox.showerror("错误", f"保存元数据失败: {e}")
            self.status_var.set("下载失败")
            return
        
        self.status_var.set(f"已下载: {safe_name}")
        messagebox.showinfo("成功", f"已下载到:\n{song_dir}")
    
    def _load_local_songs(self, page=0):
        """加载本地已下载的歌曲列表"""
        download_root = os.path.join(APP_DIR, "download")
        if not os.path.exists(download_root):
            self._show_custom_dialog("提示", "暂无本地歌曲，请先下载歌曲", "info")
            return
        
        local_songs = []
        for dir_name in os.listdir(download_root):
            dir_path = os.path.join(download_root, dir_name)
            if not os.path.isdir(dir_path):
                continue
            
            json_path = os.path.join(dir_path, f"{dir_name}.json")
            if not os.path.exists(json_path):
                json_path = os.path.join(dir_path, f"{dir_name}.json")
            
            meta_path = None
            for f in os.listdir(dir_path):
                if f.endswith('.json'):
                    meta_path = os.path.join(dir_path, f)
                    break
            
            if not meta_path or not os.path.exists(meta_path):
                continue
            
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                
                name = meta.get("name", dir_name)
                artist = meta.get("artist", "未知")
                duration = meta.get("duration", 0)
                if duration:
                    duration_sec = duration // 1000 if duration > 1000 else duration
                else:
                    duration_sec = 0
                mins = duration_sec // 60
                secs = duration_sec % 60
                duration_text = f" ({mins}:{secs:02d})" if mins > 0 else ""
                
                display_text = f"[本地] {name} - {artist}{duration_text}"
                
                # 支持 MP3 和 WAV 文件
                audio_path = None
                if meta.get("local_mp3"):
                    audio_path = os.path.join(dir_path, meta["local_mp3"])
                elif meta.get("local_wav"):
                    audio_path = os.path.join(dir_path, meta["local_wav"])
                else:
                    # 尝试查找目录中的音频文件
                    for f in os.listdir(dir_path):
                        if f.endswith(('.mp3', '.wav')):
                            audio_path = os.path.join(dir_path, f)
                            break
                
                if not audio_path or not os.path.exists(audio_path):
                    print(f"跳过 {dir_name}，音频文件不存在")
                    continue
                
                # 如果meta中没有时长，从音频文件获取
                if duration_sec == 0:
                    try:
                        from mutagen import File as MutagenFile
                        audio = MutagenFile(audio_path)
                        if audio:
                            duration_sec = int(audio.info.length)
                            print(f"从音频文件获取时长: {audio_path} -> {duration_sec}s")
                    except:
                        try:
                            temp_sound = pygame.mixer.Sound(audio_path)
                            duration_sec = int(temp_sound.get_length())
                            print(f"通过pygame获取时长: {audio_path} -> {duration_sec}s")
                        except:
                            duration_sec = 0
                
                # 重新计算显示文本
                mins = duration_sec // 60
                secs = duration_sec % 60
                duration_text = f" ({mins}:{secs:02d})" if mins > 0 else ""
                display_text = f"[本地] {name} - {artist}{duration_text}"
                
                local_songs.append({
                    "name": name,
                    "artist": artist,
                    "id": meta.get("id"),
                    "display": display_text,
                    "is_preview": False,
                    "duration": duration_sec,
                    "source": "local",
                    "dir_name": dir_name,
                    "dir_path": dir_path,
                    "mp3_path": audio_path,  # 统一使用 mp3_path 字段，可以是 .mp3 或 .wav
                    "lrc_path": os.path.join(dir_path, meta.get("local_lrc", f"{dir_name}.lrc"))
                })
            except Exception as e:
                print(f"读取 {dir_name} 元数据失败: {e}")
                continue
        
        if not local_songs:
            self._show_custom_dialog("提示", "暂无本地歌曲，请先下载歌曲", "info")
            return
        
        # 保存所有本地歌曲
        self.all_local_songs = local_songs
        self.local_songs_per_page = 20  # 每页显示20首
        
        # 设置分页
        self.current_page = page
        self.result_title_var.set("本地歌曲")
        self.current_keyword_var.set("")
        
        # 显示当前页的歌曲
        self._show_local_page(page)
        
        self.status_var.set(f"已加载 {len(local_songs)} 首本地歌曲，共 {self._get_local_total_pages()} 页")
    
    def _show_local_page(self, page):
        """显示指定页的本地歌曲"""
        if not hasattr(self, 'all_local_songs') or not self.all_local_songs:
            return
        
        start_idx = page * self.local_songs_per_page
        end_idx = start_idx + self.local_songs_per_page
        page_songs = self.all_local_songs[start_idx:end_idx]
        
        self.songs = page_songs
        self.auto_play_index = 0
        
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        for song in page_songs:
            self.song_tree.insert("", tk.END, text=song["display"], tags=("local",))
        
        if self.current_theme == "dark":
            self.song_tree.tag_configure("local", background="#1a3a5c", foreground="#64b5f6")
        else:
            self.song_tree.tag_configure("local", background="#e3f2fd", foreground="#1565c0")
        
        self._update_page_display()
    
    def _get_local_total_pages(self):
        """获取本地歌曲总页数"""
        if not hasattr(self, 'all_local_songs') or not self.all_local_songs:
            return 0
        import math
        return math.ceil(len(self.all_local_songs) / self.local_songs_per_page)
    
    def _import_local_songs(self):
        """导入本地音频文件（MP3/WAV）"""
        from tkinter import filedialog
        files = filedialog.askopenfilenames(
            title="选择本地音频文件", 
            filetypes=[("Audio files", "*.mp3 *.wav"), ("MP3 files", "*.mp3"), ("WAV files", "*.wav")]
        )
        if not files:
            return
        download_root = os.path.join(APP_DIR, "download")
        os.makedirs(download_root, exist_ok=True)
        imported_count = 0
        for audio_path in files:
            try:
                file_name = os.path.splitext(os.path.basename(audio_path))[0]
                file_ext = os.path.splitext(os.path.basename(audio_path))[1].lower()
                song_dir = os.path.join(download_root, file_name)
                os.makedirs(song_dir, exist_ok=True)
                import shutil
                
                # 根据文件类型保存
                if file_ext == '.wav':
                    dest_audio = os.path.join(song_dir, f"{file_name}.wav")
                    audio_key = "local_wav"
                else:  # mp3
                    dest_audio = os.path.join(song_dir, f"{file_name}.mp3")
                    audio_key = "local_mp3"
                
                if not os.path.exists(dest_audio):
                    shutil.copy2(audio_path, dest_audio)
                
                try:
                    import mutagen
                    audio = mutagen.File(dest_audio, easy=True)
                    name = audio.get("title", [file_name])[0] if audio.get("title") else file_name
                    artist = audio.get("artist", ["未知"])[0] if audio.get("artist") else "未知"
                    # 获取时长
                    audio_full = mutagen.File(dest_audio)
                    duration_sec = int(audio_full.info.length) if audio_full and audio_full.info else 0
                except:
                    name = file_name
                    artist = "未知"
                    duration_sec = 0
                    # 尝试用pygame获取时长
                    try:
                        temp_sound = pygame.mixer.Sound(dest_audio)
                        duration_sec = int(temp_sound.get_length())
                    except:
                        pass
                
                meta = {"name": name, "artist": artist, "id": None, "duration": duration_sec * 1000, audio_key: f"{file_name}{file_ext}"}
                meta_path = os.path.join(song_dir, f"{file_name}.json")
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)
                imported_count += 1
            except Exception as e:
                print(f"导入失败: {e}")
        if imported_count > 0:
            self._show_custom_dialog("成功", f"已导入 {imported_count} 首歌曲", "info")
            self._load_local_songs()
        else:
            self._show_custom_dialog("错误", "导入失败", "error")
        
    def _play_local_song(self, index):
        """播放本地歌曲"""
        if index < 0 or index >= len(self.songs):
            return
        
        song = self.songs[index]
        
        self.stop_flag = True
        self._stop_progress_update()
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
        self._reset_progress()
        self.is_playing = False
        
        import time
        time.sleep(0.2)
        
        self._reset_progress()
        
        self.current_song = song
        self.auto_play_index = index
        self.stop_flag = False
        
        if not os.path.exists(song["mp3_path"]):
            messagebox.showerror("错误", f"MP3文件不存在:\n{song['mp3_path']}")
            return
        
        threading.Thread(target=self._do_play_local, args=(song,), daemon=True).start()
    
    def _do_play_local(self, song):
        """在后台线程中播放本地歌曲"""
        song_name = f"{song['name']} - {song['artist']}"
        self.root.after(0, lambda: self.status_var.set(f"🎧 正在加载本地: {song_name}"))
        self.root.after(0, lambda: self.play_btn.config(state=tk.NORMAL))
        self.root.after(0, lambda: self.stop_btn.config(state=tk.NORMAL))
        self.root.after(0, lambda: self.download_btn.config(state=tk.DISABLED))
        
        try:
            if pygame.mixer.get_init():
                pygame.mixer.quit()
            
            pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=4096)
            self.current_sound = None
            self.current_temp_file = song["mp3_path"]
            pygame.mixer.music.load(song["mp3_path"])
            import mutagen
            try:
                audio = mutagen.File(song["mp3_path"])
                self.music_duration = audio.info.length
            except:
                self.music_duration = 0
            
            if self.music_duration <= 0:
                try:
                    import wave
                    wf = wave.open(song["mp3_path"], 'rb')
                    self.music_duration = wf.getnframes() / wf.getframerate()
                    wf.close()
                except:
                    self.music_duration = 256
            self.play_start_time = time_module.time()
            
            self.root.after(0, lambda sn=song_name: self.status_var.set(f"▶️ 正在播放: {sn}"))
            self.root.after(0, lambda: setattr(self, "is_playing", True))
            self.root.after(0, lambda: setattr(self, "is_paused", False))
            self.root.after(0, lambda: self.play_btn.config(text="⏸ 暂停", state=tk.NORMAL))
            
            pygame.mixer.music.play()
            
            self.root.after(100, self._start_progress_update)
            
            self._load_local_lyrics(song.get("lrc_path"))
            
            while self.is_playing and not self.stop_flag:
                elapsed_ms = (time_module.time() - self.play_start_time) * 1000
                if elapsed_ms >= self.music_duration * 1000:
                    break
                time_module.sleep(0.05)
            
            if self.stop_flag:
                if self.current_sound:
                    self.current_sound.stop()
                self.root.after(0, lambda: self.status_var.set("⏹ 已停止"))
            else:
                self.root.after(0, lambda: self.status_var.set("✅ 播放完成"))
                self.auto_play_index += 1
                if self.auto_play_index < len(self.songs):
                    self.root.after(1000, lambda: self._play_song(self.auto_play_index))
                else:
                    self.root.after(0, lambda: self.status_var.set("🎉 所有本地歌曲播放完成"))
        
        except Exception as e:
            error_msg = f"播放失败: {e}"
            self.root.after(0, lambda msg=error_msg: self.status_var.set(msg))
        
        finally:
            self.root.after(0, lambda: setattr(self, "is_playing", False))
            self.root.after(0, lambda: setattr(self, "is_paused", False))
            self.root.after(0, lambda: self.play_btn.config(text="▶ 播放", state=tk.NORMAL))
    
    def _load_local_lyrics(self, lrc_path):
        """从本地LRC文件加载歌词"""
        print(f"尝试加载歌词，路径: {lrc_path}")
        if not lrc_path or not os.path.exists(lrc_path):
            print(f"歌词文件不存在: {lrc_path}")
            # 尝试在歌曲目录下查找所有 .lrc 文件
            if lrc_path:
                song_dir = os.path.dirname(lrc_path)
                if os.path.exists(song_dir):
                    for f in os.listdir(song_dir):
                        if f.endswith('.lrc'):
                            lrc_path = os.path.join(song_dir, f)
                            print(f"找到歌词文件: {lrc_path}")
                            break
            
            if not lrc_path or not os.path.exists(lrc_path):
                self.root.after(0, lambda: self._update_lyric_display("暂无歌词，正在自动搜索..."))
                # 启用搜索歌词按钮，允许重新搜索
                self.root.after(0, lambda: self.search_lyrics_btn.config(state=tk.NORMAL))
                self.root.after(0, lambda: self.save_lyrics_btn.config(state=tk.DISABLED))
                self.root.after(0, lambda: self.delete_lyrics_btn.config(state=tk.DISABLED))
                
                # 自动搜索歌词
                if self.current_song:
                    song_name = self.current_song.get("name", "")
                    artist_name = self.current_song.get("artist", "")
                    if song_name:
                        self.root.after(500, lambda: self._search_lyrics_for_local(auto_save=True))
                return
        
        try:
            with open(lrc_path, "r", encoding="utf-8") as f:
                lrc_text = f.read()
            
            print(f"歌词文件大小: {len(lrc_text)} 字符")
            self.current_lrc = lrc_text
            lyrics = self._parse_lyrics(lrc_text)
            print(f"解析歌词结果: {len(lyrics) if isinstance(lyrics, list) else '未解析'} 行")
            self.root.after(0, lambda l=lyrics: self._update_lyric_display(l))
            # 有歌词时启用搜索按钮（允许重新搜索），启用保存按钮，启用删除按钮
            self.root.after(0, lambda: self.search_lyrics_btn.config(state=tk.NORMAL))
            self.root.after(0, lambda: self.save_lyrics_btn.config(state=tk.DISABLED))
            self.root.after(0, lambda: self.delete_lyrics_btn.config(state=tk.NORMAL))
        except Exception as e:
            print(f"加载本地歌词失败: {e}")
            self.root.after(0, lambda: self._update_lyric_display("歌词加载失败"))
            self.root.after(0, lambda: self.search_lyrics_btn.config(state=tk.NORMAL))
            self.root.after(0, lambda: self.save_lyrics_btn.config(state=tk.DISABLED))
            self.root.after(0, lambda: self.delete_lyrics_btn.config(state=tk.DISABLED))
    
    def _search_lyrics_for_local(self, auto_save=False, force=False):
        """为当前播放的本地歌曲搜索歌词 - 支持多种歌手-歌名格式
        
        Args:
            auto_save: 是否自动保存歌词到本地
            force: 是否强制重新搜索（即使已有歌词）
        """
        if not self.current_song:
            self._show_custom_dialog("提示", "请先播放一首歌曲", "info")
            return
        
        song_name = self.current_song.get("name", "")
        artist_name = self.current_song.get("artist", "")
        
        if not song_name:
            self._show_custom_dialog("提示", "无法获取歌曲名称", "error")
            return
        
        # 如果已有歌词且不是强制搜索，提示用户
        if not force and not auto_save and (self.current_lrc or (hasattr(self, 'current_lyrics') and self.current_lyrics)):
            if not self._show_confirm_dialog("重新搜索", "当前已有歌词，确定要重新搜索吗？"):
                return
        
        self.status_var.set(f"正在搜索歌词: {song_name} - {artist_name}...")
        self.search_lyrics_btn.config(state=tk.DISABLED)
        self.save_lyrics_btn.config(state=tk.DISABLED)
        self.delete_lyrics_btn.config(state=tk.DISABLED)
        
        # 清空当前歌词
        self.current_lrc = ""
        self.current_lyrics = []
        self._update_lyric_display("正在搜索歌词...")
        
        # 构建多种搜索关键词组合
        search_combos = self._build_search_combos(song_name, artist_name)
        
        # 使用第一个组合作为主要搜索
        primary_song, primary_artist = search_combos[0]
        self._search_lyrics(primary_song, primary_artist)
        
        # 如果主要搜索失败，尝试其他组合
        self._search_with_fallback(search_combos, 1)
        
        # 等待搜索结果后启用保存按钮，若 auto_save 则自动保存
        def check_lyrics_loaded():
            if self.current_lrc or (hasattr(self, 'current_lyrics') and self.current_lyrics):
                self.search_lyrics_btn.config(state=tk.NORMAL)
                self.save_lyrics_btn.config(state=tk.NORMAL)
                self.delete_lyrics_btn.config(state=tk.DISABLED)
                if auto_save:
                    self.status_var.set("歌词搜索完成，正在自动保存...")
                    self.root.after(0, lambda: self._save_lyrics_to_local(silent=True))
                else:
                    self.status_var.set("歌词搜索完成，点击「保存歌词」保存到本地")
            else:
                self.root.after(500, check_lyrics_loaded)
        
        self.root.after(2000, check_lyrics_loaded)
    
    def _build_search_combos(self, song_name, artist_name):
        """构建多种搜索组合，处理歌手-歌名顺序不同的情况"""
        combos = []
        
        # 清理歌曲名和歌手名
        clean_name = self._clean_song_name(song_name)
        clean_artist = artist_name.strip() if artist_name else ""
        
        # 处理文件名中可能包含 "歌手 - 歌名" 格式
        # 如果 song_name 中包含分隔符，尝试拆分
        potential_artist, potential_song = self._extract_artist_song_from_name(song_name)
        
        if potential_artist and potential_song:
            # 文件名包含 "歌手 - 歌名" 或 "歌名 - 歌手"
            # 组合1: 提取的歌手作为artist, 提取的歌名作为song
            combos.append((potential_song, potential_artist))
            # 组合2: 提取的歌名作为song, 提取的歌手作为artist（已经在上面）
            
        # 组合3: 原始参数
        combos.append((clean_name, clean_artist))
        # 组合4: 只有歌名
        combos.append((clean_name, ""))
        # 组合5: 歌名在前，歌手在后（如果之前不是这样）
        if clean_artist:
            combos.append((clean_artist, clean_name))
        
        # 去重
        unique_combos = []
        seen = set()
        for s, a in combos:
            key = f"{s.strip().lower()}|{a.strip().lower()}"
            if key not in seen:
                seen.add(key)
                unique_combos.append((s, a))
        
        return unique_combos
    
    def _extract_artist_song_from_name(self, name):
        """从文件名中提取可能的歌手和歌名"""
        import re
        
        # 常见分隔符
        separators = [r'\s*[-–—]\s*', r'\s*【]\s*', r'\s*\[\]\s*']
        
        for sep in separators:
            parts = re.split(sep, name, maxsplit=1)
            if len(parts) == 2:
                part1 = parts[0].strip()
                part2 = parts[1].strip()
                # 过滤太短的（可能是噪声）
                if len(part1) > 1 and len(part2) > 1:
                    # 假设 part1 可能是歌手或歌名
                    # 如果 part1 看起来像歌名（包含更多中文字符），则可能顺序颠倒
                    return part1, part2
        
        return None, None
    
    def _search_with_fallback(self, combos, start_index):
        """当主要搜索失败时，尝试其他组合"""
        if start_index >= len(combos):
            return
        
        # 检查当前是否已找到歌词
        def try_next():
            if self.current_lrc or (hasattr(self, 'current_lyrics') and self.current_lyrics):
                return  # 已经找到歌词
            
            if start_index >= len(combos):
                return  # 所有组合都试过了
            
            song, artist = combos[start_index]
            self.status_var.set(f"尝试搜索: {song} - {artist}...")
            
            # 临时重写 _search_lyrics 以尝试新组合
            # 但 _search_lyrics 是异步的，所以直接调用 _fetch_lyrics
            threading.Thread(
                target=self._fetch_lyrics_with_callback,
                args=(song, artist, None, lambda: self._search_with_fallback(combos, start_index + 1)),
                daemon=True
            ).start()
        
        # 延迟一点再尝试，等待主要搜索完成
        self.root.after(3000, try_next)
    
    def _fetch_lyrics_with_callback(self, song_name, artist_name, song_id, callback):
        """获取歌词，完成后调用回调函数"""
        try:
            # 检查是否已有结果
            if self.current_lrc or (hasattr(self, 'current_lyrics') and self.current_lyrics):
                if callback:
                    callback()
                return
            
            self._fetch_lyrics(song_name, artist_name, song_id)
        except:
            pass
        
        # 延迟调用回调，等待搜索完成
        self.root.after(2000, lambda: callback() if callback else None)
    
    def _save_lyrics_to_local(self, silent=False):
        """保存当前歌词到本地歌曲目录
        
        Args:
            silent: 是否静默保存（不显示对话框）
        """
        if not self.current_song:
            if not silent:
                self._show_custom_dialog("提示", "请先播放一首歌曲", "info")
            return
        
        if not self.current_lrc and not (hasattr(self, 'current_lyrics') and self.current_lyrics):
            if not silent:
                self._show_custom_dialog("提示", "暂无歌词可保存，请先搜索歌词", "error")
            return
        
        song_dir = self.current_song.get("dir_path")
        if not song_dir or not os.path.exists(song_dir):
            if not silent:
                self._show_custom_dialog("错误", "歌曲目录不存在", "error")
            return
        
        # 生成歌词文件名
        lrc_filename = self.current_song.get("dir_name", "unknown") + ".lrc"
        lrc_path = os.path.join(song_dir, lrc_filename)
        
        try:
            # 保存歌词
            with open(lrc_path, "w", encoding="utf-8") as f:
                if self.current_lrc:
                    f.write(self.current_lrc)
                elif hasattr(self, 'current_lyrics') and self.current_lyrics:
                    for time_sec, text in self.current_lyrics:
                        minutes = int(time_sec) // 60
                        seconds = int(time_sec) % 60
                        millis = int((time_sec - int(time_sec)) * 1000)
                        f.write(f"[{minutes:02d}:{seconds:02d}.{millis:03d}]{text}\n")
            
            # 更新元数据
            meta_path = os.path.join(song_dir, self.current_song.get("dir_name", "unknown") + ".json")
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                meta["local_lrc"] = lrc_filename
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)
            
            # 更新歌曲信息中的歌词路径
            self.current_song["lrc_path"] = lrc_path
            
            if not silent:
                self._show_custom_dialog("成功", f"歌词已保存到:\n{lrc_path}", "info")
            
            self.status_var.set("歌词保存成功")
            self.save_lyrics_btn.config(state=tk.DISABLED)
            
            # 重新加载歌词显示
            self._load_local_lyrics(lrc_path)
            
        except Exception as e:
            if not silent:
                self._show_custom_dialog("错误", f"保存歌词失败:\n{e}", "error")
            self.status_var.set("保存歌词失败")
    
    def _show_color_picker(self):
        """显示字体颜色选择器"""
        color_window = tk.Toplevel(self.root)
        color_window.title("选择字体颜色")
        color_window.geometry("320x280")
        color_window.resizable(False, False)
        color_window.transient(self.root)
        color_window.grab_set()
        
        # 居中显示
        self._center_window(color_window, 320, 280)
        
        # 常用颜色预设
        common_colors = [
            ("白色", "#ffffff"),
            ("黄色", "#ffff00"),
            ("绿色", "#00ff00"),
            ("青色", "#00ffff"),
            ("粉色", "#ff69b4"),
            ("橙色", "#ffa500"),
            ("红色", "#ff0000"),
            ("浅蓝", "#87ceeb"),
            ("紫色", "#da70d6"),
            ("金色", "#ffd700"),
        ]
        
        # 获取当前颜色
        current_color = self._current_playing_color
        
        tk.Label(color_window, text="当前播放行颜色", font=("Microsoft YaHei", 10, "bold")).pack(pady=(15, 10))
        
        # 显示当前颜色
        current_frame = tk.Frame(color_window)
        current_frame.pack(pady=5)
        tk.Label(current_frame, text="当前：").pack(side=tk.LEFT)
        current_preview = tk.Label(current_frame, text="    ", bg=current_color, relief="sunken")
        current_preview.pack(side=tk.LEFT)
        self._current_playing_color = current_color
        
        # 常用颜色按钮
        tk.Label(color_window, text="常用颜色", font=("Microsoft YaHei", 9)).pack(pady=(10, 5))
        colors_frame = tk.Frame(color_window)
        colors_frame.pack(pady=5)
        
        def set_color(color, btn=None):
            """设置颜色"""
            self.lyric_tree.tag_configure("playing", foreground=color, anchor="center", font=("Microsoft YaHei", 15, "bold"))
            self._current_playing_color = color
            current_preview.config(bg=color)
            self.status_var.set(f"歌词高亮颜色已设置为: {color}")
            # 更新所有播放行的颜色
            self._refresh_playing_color(color)
            # 更新浮动歌词窗口颜色
            if self.floating_lyric_label and self.floating_lyric_label.winfo_exists():
                self.floating_lyric_label.config(fg=color)
            # 保存配置
            self._save_config()
        
        for i, (name, color) in enumerate(common_colors):
            row = i // 5
            col = i % 5
            btn = tk.Button(colors_frame, bg=color, width=3, height=2, 
                          command=lambda c=color: set_color(c),
                          relief="raised", bd=2)
            btn.grid(row=row, column=col, padx=3, pady=3)
            # 显示颜色名称（鼠标悬停时）
            btn.create_tooltip = name
        
        # 自定义颜色按钮
        custom_frame = tk.Frame(color_window)
        custom_frame.pack(pady=15)
        
        def pick_custom_color():
            """打开系统颜色选择器"""
            from tkinter import colorchooser
            color = colorchooser.askcolor(color=self._current_playing_color, title="选择自定义颜色")
            if color[1]:
                set_color(color[1])
        
        tk.Button(custom_frame, text="自定义颜色...", command=pick_custom_color, 
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=5)
        
        # 关闭按钮
        tk.Button(color_window, text="关闭", command=color_window.destroy, 
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=5)
    
    def _refresh_playing_color(self, color):
        """刷新所有正在播放行的颜色"""
        if not hasattr(self, 'lyric_tree'):
            return
        items = self.lyric_tree.get_children()
        for item in items:
            tags = self.lyric_tree.item(item, "tags")
            if "playing" in tags:
                self.lyric_tree.item(item, tags=("playing",))
    
    def _delete_local_lyrics(self):
        """删除当前歌曲的本地歌词"""
        if not self.current_song:
            self._show_custom_dialog("提示", "请先播放一首歌曲", "info")
            return
        
        lrc_path = self.current_song.get("lrc_path")
        if not lrc_path or not os.path.exists(lrc_path):
            self._show_custom_dialog("提示", "本地没有歌词文件", "info")
            return
        
        # 确认删除
        if not self._show_confirm_dialog("确认", "确定要删除本地歌词吗？\n删除后可以重新搜索。"):
            return
        
        try:
            # 删除歌词文件
            os.remove(lrc_path)
            print(f"已删除歌词文件: {lrc_path}")
            
            # 更新元数据
            song_dir = self.current_song.get("dir_path")
            if song_dir:
                meta_path = os.path.join(song_dir, self.current_song.get("dir_name", "unknown") + ".json")
                if os.path.exists(meta_path):
                    with open(meta_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    if "local_lrc" in meta:
                        del meta["local_lrc"]
                    with open(meta_path, "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=2)
            
            # 更新歌曲信息
            self.current_song["lrc_path"] = None
            self.current_lrc = ""
            self.current_lyrics = []
            
            # 更新UI
            self._update_lyric_display("歌词已删除，可点击搜索按钮重新搜索")
            self.search_lyrics_btn.config(state=tk.NORMAL)
            self.save_lyrics_btn.config(state=tk.DISABLED)
            self.delete_lyrics_btn.config(state=tk.DISABLED)
            self.status_var.set("歌词已删除")
            
        except Exception as e:
            print(f"删除歌词失败: {e}")
            self._show_custom_dialog("错误", f"删除歌词失败:\n{e}", "error")
    
    def _show_confirm_dialog(self, title, message):
        """显示确认对话框，返回True/False"""
        result = messagebox.askyesno(title, message)
        return result
    
    def _show_about_dialog(self):
        """显示关于对话框，说明程序功能和快捷键"""
        dialog = tk.Toplevel(self.root)
        dialog.title("关于 - MP3 音乐播放器")
        dialog.geometry("480x560")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)
        
        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - 480) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - 560) // 2
        dialog.geometry(f"+{x}+{y}")
        
        tk.Label(dialog, text="🎵 MP3 音乐播放器",
                 font=("Microsoft YaHei", 16, "bold"), fg="#1976D2").pack(pady=(20, 5))
        tk.Label(dialog, text="版本 1.0.0 制作：丁丁", font=("Microsoft YaHei", 9), fg="#666").pack()
        
        ttk.Separator(dialog, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=30, pady=10)
        
        func_frame = tk.Frame(dialog)
        func_frame.pack(padx=30, anchor="w")
        tk.Label(func_frame, text="📋 程序功能", font=("Microsoft YaHei", 10, "bold"), fg="#333").pack(anchor="w")
        for feat in ["• 搜索和播放网络音乐", "• 下载 MP3 音乐到本地",
                     "• 导入/管理本地歌曲目录（支持MP3/WAV）", "• 自动搜索歌词（LRC）",
                     "• 桌面悬浮歌词显示（支持拖拽）", "• 自定义歌词字体颜色"]:
            tk.Label(func_frame, text=feat, font=("Microsoft YaHei", 9), fg="#555").pack(anchor="w")
        
        shortcut_frame = tk.Frame(dialog)
        shortcut_frame.pack(padx=30, pady=(10, 0), anchor="w")
        tk.Label(shortcut_frame, text="⌨ 快捷键 / 操作", font=("Microsoft YaHei", 10, "bold"), fg="#333").pack(anchor="w")
        for sc in ["• 搜索框 Enter：搜索歌曲", "• 双击歌曲：播放",
                   "• 进度条点击/拖拽：跳转位置", "• 悬浮歌词双击：显示主界面",
                   "",
                   "  全局热键（即使窗口隐藏也能响应）:",
                   "• Ctrl+F7：播放上一首",
                   "• Ctrl+F8：播放下一首",
                   "• Ctrl+F10：停止播放并隐藏界面",
                   "• Ctrl+F11：显示主界面",
                   "• Ctrl+F12：隐藏界面仅显示浮动歌词"]:
            tk.Label(shortcut_frame, text=sc, font=("Microsoft YaHei", 9), fg="#555").pack(anchor="w")
        
        ok_btn = ttk.Button(dialog, text="确定", command=dialog.destroy, width=15)
        ok_btn.pack(pady=20)
        
    def _delete_selected_song(self):
        """删除选中的本地歌曲目录"""
        selection = self.song_tree.selection()
        if not selection:
            self._show_custom_dialog("提示", "请先选择要删除的歌曲", "warning")
            return
        
        item_id = selection[0]
        index = int(self.song_tree.index(item_id))
        if index < 0 or index >= len(self.songs):
            return
        
        song = self.songs[index]
        if song.get("source") != "local":
            self._show_custom_dialog("提示", "只能删除本地歌曲", "warning")
            return
        
        dir_path = song.get("dir_path")
        if not dir_path or not os.path.exists(dir_path):
            self._show_custom_dialog("错误", "歌曲目录不存在", "error")
            return
        
        song_name = f"{song['name']} - {song['artist']}"
        confirm = messagebox.askyesno(
            "确认删除",
            f"确定要删除以下歌曲吗？\n\n{song_name}\n\n将删除该目录下的MP3、LRC和JSON文件，此操作不可恢复！",
        )
        
        if not confirm:
            return
        
        try:
            import shutil
            shutil.rmtree(dir_path)
            
            was_playing = (self.current_song and self.current_song.get("dir_path") == dir_path)
            if was_playing:
                self.stop_flag = True
                self._stop_progress_update()
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
                self._reset_progress()
                self.is_playing = False
            
            self.delete_btn.config(state=tk.DISABLED)
            
            self._load_local_songs()
            
            self.status_var.set(f"已删除: {song_name}")
            self._show_custom_dialog("成功", f"已删除:\n{dir_path}", "info")
        except Exception as e:
            self._show_custom_dialog("错误", f"删除失败: {e}", "error")
            self.status_var.set("删除失败")
    
    def _cleanup(self, temp_file):
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except:
                pass
    
    def _cleanup_all_temp_files(self):
        """清理所有旧的临时音乐文件"""
        try:
            dir_path = APP_DIR
            for filename in os.listdir(dir_path):
                if filename.startswith("temp_music_") and filename.endswith(".mp3"):
                    file_path = os.path.join(dir_path, filename)
                    try:
                        os.remove(file_path)
                    except:
                        pass
        except:
            pass
                
    def _stop(self):
        """停止播放"""
        self.stop_flag = True
        self._stop_progress_update()
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
        self._reset_progress()
        self.is_playing = False
        self.is_paused = False
        self.status_var.set("已停止")
        self.play_btn.config(text="▶ 播放", state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        self.download_btn.config(state=tk.DISABLED)
        self.delete_btn.config(state=tk.DISABLED)

if __name__ == "__main__":
    root = tk.Tk()
    root.title("音乐播放器")
    root.geometry("850x700")
    root.resizable(True, True)
    
    # 主窗口居中显示在屏幕中央
    root.update_idletasks()
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    win_w = root.winfo_width()
    win_h = root.winfo_height()
    x = (screen_w - win_w) // 2
    y = (screen_h - win_h) // 2
    root.geometry(f"+{x}+{y}")
    
    app = MusicPlayer(root)
    root.mainloop()