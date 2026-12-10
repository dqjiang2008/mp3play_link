import subprocess
import sys
import os
import urllib.request
import threading
import tkinter as tk
from tkinter import ttk, messagebox
import json
import time as time_module
import sqlite3
import locale
import queue

APP_VERSION = "1.2.0"

# musicdl 可用标志
try:
    from musicdl.musicdl import MusicClient as MusicDlClient
    MUSICDL_AVAILABLE = True
except ImportError:
    MUSICDL_AVAILABLE = False

# 完整版下载窗口使用的音源映射（中文名 -> musicdl 客户端类名）
MUSICDL_SOURCE_MAP = {
    "网易云音乐": "NeteaseMusicClient",
    "QQ音乐": "QQMusicClient",
    "酷狗音乐": "KugouMusicClient",
    "酷我音乐": "KuwoMusicClient",
    "咪咕音乐": "MiguMusicClient",
    "千千音乐": "QianqianMusicClient",
}
MUSICDL_SOURCE_CN = {v: k for k, v in MUSICDL_SOURCE_MAP.items()}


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
# SQLite 元数据库（替代原来每首歌一个 JSON 文件）
DB_FILE = os.path.join(APP_DIR, "download_metadata.db")
DOWNLOAD_ROOT = os.path.join(APP_DIR, "download")
# 临时文件目录（播放缓存等，统一放在 temp 下，保持主目录整洁）
TEMP_DIR = os.path.join(APP_DIR, "temp")
os.makedirs(TEMP_DIR, exist_ok=True)
# 支持的音频扩展名（无损格式直接保留原文件，不做转码）
AUDIO_EXTS = (".mp3", ".flac", ".wav", ".m4a", ".ogg", ".aac", ".ape", ".wma")
# 临时下载目录（搜索/下载过程中的中间文件，退出时统一清理）
TEMP_DL_DIR = os.path.join(TEMP_DIR, "musicdl_downloads")
LEGACY_TEMP_DL_DIRS = (
    os.path.join(APP_DIR, "musicdl_downloads"),
    os.path.join(APP_DIR, "musicdl_outputs"),
)

try:
    locale.setlocale(locale.LC_COLLATE, "zh_CN.UTF-8")
except locale.Error:
    pass  # 系统不支持中文排序时退回按 Unicode 排序

# 字母开头的歌名按拼音首字母参与排序（Happy -> h，k歌之王 -> k）
_SORT_INITIALS = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    "啊波吃的地鹅发哥喝衣鸡科勒摸呢哦坡七日思特乌威屋西一字"
))


def _song_sort_key(text):
    """歌名拼音排序键，兼容字母开头和中文混合的歌名。"""
    normalized = "".join(
        _SORT_INITIALS.get(ch.lower(), ch) if ch.isascii() and ch.isalpha() else ch
        for ch in (text or "")
    )
    try:
        return locale.strxfrm(normalized)
    except Exception:
        return normalized


# 本地歌曲排序方式（key, 菜单标签, 按钮短标签, 切换字段时的默认是否为降序）
LOCAL_SORT_OPTIONS = (
    ("name",     "按歌名",       "歌名",     False),
    ("artist",   "按歌手",       "歌手",     False),
    ("duration", "按时长",       "时长",     True),
    ("mtime",    "按文件时间",   "文件时间", True),
    ("size",     "按文件大小",   "大小",     True),
    ("ext",      "按音频格式",   "格式",     False),
    ("lyric",    "按有无歌词",   "歌词",     True),
    ("source",   "按数据来源",   "来源",     False),
    ("added",    "按入库时间",   "入库时间", True),
)
LOCAL_SORT_SHORT_LABELS = {k: s for k, _m, s, _r in LOCAL_SORT_OPTIONS}
LOCAL_SORT_DEFAULTS = {k: r for k, _m, _s, r in LOCAL_SORT_OPTIONS}


def _preview_from_meta(raw, fee=None):
    """根据音乐源元数据预判是否为试听片段（VIP / 无版权通常只能试听 30 秒）。

    - 网易云：fee 字段，1=VIP、2=数字专辑、8=无版权
    - 百度 / QQ：会员或付费标记
    """
    if fee is not None:
        try:
            return int(fee) in (1, 2, 8)
        except (TypeError, ValueError):
            return False
    for key in ("vip", "is_vip", "pay_type", "charge"):
        if raw.get(key) in (1, "1", True):
            return True
    pay = raw.get("pay")
    if isinstance(pay, dict):
        return bool(pay.get("pay_play") or pay.get("pay_download"))
    return pay in (1, "1", True)


def _db_connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def _db_init():
    """初始化数据库，兼容旧版缺少字段的表。"""
    conn = _db_connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                song_name TEXT NOT NULL,
                artist TEXT NOT NULL,
                duration REAL,
                file_path TEXT,
                local_mp3 TEXT,
                local_wav TEXT,
                lrc_path TEXT,
                dir_name TEXT,
                song_id TEXT,
                source TEXT,
                downloaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(downloads)")}
        for column, decl in (("song_id", "TEXT"), ("source", "TEXT")):
            if column not in columns:
                conn.execute(f"ALTER TABLE downloads ADD COLUMN {column} {decl}")
        try:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_downloads_dir_name ON downloads(dir_name)")
        except sqlite3.Error:
            pass  # 旧数据若存在重复目录名则忽略
        conn.commit()
    finally:
        conn.close()


def _db_upsert_song(song_name, artist, dir_name, duration=0,
                    local_mp3=None, local_wav=None, lrc_path=None,
                    song_id=None, source=None):
    """写入或更新本地歌曲元数据，以目录名作为唯一标识。"""
    _db_init()
    conn = _db_connect()
    try:
        conn.execute("DELETE FROM downloads WHERE dir_name = ?", (dir_name,))
        conn.execute(
            """INSERT INTO downloads
               (song_name, artist, duration, file_path, local_mp3, local_wav, lrc_path, dir_name, song_id, source)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (song_name or "", artist or "未知", duration or 0,
             os.path.join(dir_name, local_mp3 or local_wav or ""),
             local_mp3, local_wav, lrc_path, dir_name, song_id, source)
        )
        conn.commit()
    finally:
        conn.close()


def _db_upsert_downloaded_song(song, dir_name, file_ext, duration=None, source="local"):
    """下载统一规则：目录名固定为“歌名 - 歌手”，元数据直接取搜索结果，不再猜测。"""
    file_ext = file_ext.lower()
    audio_name = f"{dir_name}{file_ext}"
    is_wav = file_ext == ".wav"
    _db_upsert_song(
        song.get("name") or dir_name,
        song.get("artist") or "未知",
        dir_name,
        duration=duration if duration is not None else (song.get("duration") or 0),
        # local_mp3 记录主音频文件名，无损格式（flac 等）同样写在这里，不做转码
        local_mp3=None if is_wav else audio_name,
        local_wav=audio_name if is_wav else None,
        lrc_path=f"{dir_name}.lrc",
        song_id=song.get("id"),
        source=source
    )


def _db_get_songs():
    _db_init()
    conn = _db_connect()
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM downloads")]
    finally:
        conn.close()


def _db_update_lrc(dir_name, lrc_path):
    _db_init()
    conn = _db_connect()
    try:
        conn.execute("UPDATE downloads SET lrc_path = ? WHERE dir_name = ?", (lrc_path, dir_name))
        conn.commit()
    finally:
        conn.close()


def _db_delete_song(dir_name):
    _db_init()
    conn = _db_connect()
    try:
        conn.execute("DELETE FROM downloads WHERE dir_name = ?", (dir_name,))
        conn.commit()
    finally:
        conn.close()


def _build_artist_hints(dir_names):
    """目录名中反复出现的名字大概率是歌手名，用来区分“歌手-歌名”和“歌名-歌手”。"""
    counts = {}
    for name in dir_names:
        for sep in (" - ", "-", "—"):
            if sep in name:
                left, right = name.rsplit(sep, 1)
                for part in (left.strip(), right.strip()):
                    if part:
                        counts[part] = counts.get(part, 0) + 1
                break
    return {part: count for part, count in counts.items() if count >= 2}


def _make_song_dir_name(name, artist):
    """统一下载目录命名规则：歌名 - 歌手，并替换非法文件名字符。"""
    safe_name = f"{name or '未知'} - {artist or '未知'}"
    for char in ['\\', '/', ':', '*', '?', '"', '<', '>', '|']:
        safe_name = safe_name.replace(char, '_')
    safe_name = safe_name.strip()
    return safe_name or "unknown"


def _guess_name_artist(dir_name, artist_hints=None):
    """从旧目录名推断歌名和歌手，优先采用反复出现的歌手名。"""
    parts = None
    used_sep = None
    for sep in (" - ", "-", "—"):
        if sep in dir_name:
            left, right = dir_name.rsplit(sep, 1)
            if left.strip() and right.strip():
                parts = (left.strip(), right.strip())
                used_sep = sep
                break
    if not parts:
        return dir_name, "未知"
    left, right = parts
    # 无空格的“歌手-歌名”是老目录下的常见写法
    if used_sep in ("-", "—"):
        return right, left
    hints = artist_hints or {}
    left_count = hints.get(left, 0)
    right_count = hints.get(right, 0)
    if left_count > right_count:
        return right, left          # 歌手 - 歌名
    if right_count > left_count:
        return left, right          # 歌名 - 歌手
    return left, right              # 默认与程序下载命名一致：歌名 - 歌手


def _audio_duration(path):
    try:
        from mutagen import File as MutagenFile
        audio = MutagenFile(path)
        return int(audio.info.length) if audio and audio.info else 0
    except Exception:
        return 0


def _db_sync_from_disk():
    """把 download 目录中尚未入库的旧歌曲补录到 SQLite，不改动任何音频文件。"""
    _db_init()
    if not os.path.isdir(DOWNLOAD_ROOT):
        return 0
    conn = _db_connect()
    added = 0
    try:
        dir_names = [d for d in os.listdir(DOWNLOAD_ROOT)
                     if os.path.isdir(os.path.join(DOWNLOAD_ROOT, d))]
        hints = _build_artist_hints(dir_names)

        # 修正旧版自动补录的歌名/歌手，不触碰用户主动导入或下载的歌曲
        for row in conn.execute("SELECT dir_name FROM downloads WHERE source = 'legacy'").fetchall():
            name, artist = _guess_name_artist(row[0], hints)
            conn.execute("UPDATE downloads SET song_name = ?, artist = ? WHERE dir_name = ?",
                         (name, artist, row[0]))

        known = {row[0] for row in conn.execute("SELECT dir_name FROM downloads")}
        for dir_name in dir_names:
            dir_path = os.path.join(DOWNLOAD_ROOT, dir_name)
            if not os.path.isdir(dir_path) or dir_name in known:
                continue
            mp3_file = wav_file = lrc_file = None
            for f in os.listdir(dir_path):
                low = f.lower()
                if low.endswith('.wav'):
                    if wav_file is None:
                        wav_file = f
                elif low.endswith(AUDIO_EXTS):
                    if mp3_file is None:
                        mp3_file = f
                elif low.endswith('.lrc') and lrc_file is None:
                    lrc_file = f
            audio_file = mp3_file or wav_file
            if not audio_file:
                continue
            name, artist = _guess_name_artist(dir_name, hints)
            conn.execute(
                """INSERT INTO downloads
                   (song_name, artist, duration, file_path, local_mp3, local_wav, lrc_path, dir_name, song_id, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)""",
                (name, artist, _audio_duration(os.path.join(dir_path, audio_file)),
                 os.path.join(dir_name, audio_file), mp3_file, wav_file,
                 lrc_file, dir_name, "legacy")
            )
            added += 1
        conn.commit()
    finally:
        conn.close()
    return added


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
        self.search_results = {}  # 缓存搜索结果 {(keyword, page): songs}
        # 全局热键回调不在 Tk 主线程，用队列切回主线程执行
        self._hotkey_queue = queue.Queue()
        self.current_search_keyword = ""
        self.current_search_page = 0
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

        self.root.after(50, self._process_hotkey_queue)

        # UI创建完成后，再次应用主题确保所有控件颜色正确
        self._apply_theme(self.current_theme)
        self._update_lyric_display([])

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
            
    @staticmethod
    def _preview_status_text(base, songs):
        """在状态文本后追加试听数量提示，便于快速判断。"""
        preview_count = sum(1 for s in songs if s.get("is_preview"))
        if preview_count:
            return f"{base}（{preview_count} 首试听）"
        return base

    @staticmethod
    def _ensure_preview_mark(song):
        """确保试听歌曲的显示文本带有 [试听] 标记。"""
        if song.get("is_preview") and "[试听]" not in song.get("display", ""):
            song["display"] = song.get("display", "") + " [试听]"

    def _configure_song_tree_tags(self):
        """统一配置歌曲列表标签颜色，兼容 light / dark / qqmusic 三种主题。"""
        if not hasattr(self, "song_tree"):
            return
        theme = getattr(self, "current_theme", "light")
        if theme == "dark":
            colors = {
                "free": ("#2e4a2e", "#81c784"),
                "preview": ("#4a3a10", "#ffca28"),
                "local": ("#1a3a5c", "#64b5f6"),
            }
        elif theme == "qqmusic":
            colors = {
                "free": ("#102a1f", "#5be0a0"),
                "preview": ("#3a2f10", "#ffd54f"),
                "local": ("#0d2b3a", "#00bfff"),
            }
        else:
            colors = {
                "free": ("#e8f5e9", "#2e7d32"),
                "preview": ("#fff8e1", "#e65100"),
                "local": ("#e3f2fd", "#1565c0"),
            }
        for tag, (bg, fg) in colors.items():
            self.song_tree.tag_configure(tag, background=bg, foreground=fg)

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
            style.configure("TCombobox", fieldbackground="#1e1e1e", background="#3d3d3d",
                            foreground="#ffffff", arrowcolor="#ffffff")
            style.map("TCombobox", fieldbackground=[("readonly", "#1e1e1e")],
                      foreground=[("readonly", "#ffffff")])
            style.configure("TCheckbutton", background="#2d2d2d", foreground="#ffffff")
            style.configure("TProgressbar", background="#4CAF50", troughcolor="#3d3d3d")
            style.configure("Horizontal.TScale", background="#4CAF50", troughcolor="#1e1e1e",
                            bordercolor="#555555", lightcolor="#3d3d3d", darkcolor="#1e1e1e")
            style.configure("Lyric.Treeview", background="#1e1e1e", foreground="#ffffff", fieldbackground="#1e1e1e")
            self.root.configure(bg="#2d2d2d")
            if hasattr(self, 'progress_canvas'):
                self.progress_canvas.configure(bg="#3d3d3d", highlightbackground="#555555")
            if hasattr(self, 'lyric_tree'):
                self.lyric_tree.configure(style="Lyric.Treeview")
                self.lyric_tree.tag_configure("normal", foreground="#ffffff")
                self.lyric_tree.tag_configure("empty", foreground="#777777")
                self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color)
        elif theme == "qqmusic":
            # 千千静听经典主题（TT2009/TT2010 风格）：极深色背景 + 蓝绿色高光
            style.configure("TFrame", background="#0a0a0a")
            style.configure("TLabel", background="#0a0a0a", foreground="#ffffff")
            style.configure("TButton", background="#222222", foreground="#00bfff", font=("Microsoft YaHei", 10))
            style.configure("TLabelframe", background="#0a0a0a", foreground="#00bfff")
            style.configure("TLabelframe.Label", background="#0a0a0a", foreground="#00bfff")
            style.configure("Treeview", background="#141414", foreground="#ffffff", fieldbackground="#141414")
            style.configure("Treeview.Heading", background="#1e1e1e", foreground="#00bfff")
            style.configure("TEntry", fieldbackground="#1e1e1e", foreground="#ffffff")
            style.configure("TCombobox", fieldbackground="#1e1e1e", background="#222222",
                            foreground="#00bfff", arrowcolor="#00bfff")
            style.map("TCombobox", fieldbackground=[("readonly", "#1e1e1e")],
                      foreground=[("readonly", "#00bfff")])
            style.configure("TCheckbutton", background="#0a0a0a", foreground="#00bfff")
            style.configure("TProgressbar", background="#00bfff", troughcolor="#222222")
            style.configure("Horizontal.TScale", background="#00bfff", troughcolor="#141414",
                            bordercolor="#333333", lightcolor="#222222", darkcolor="#141414")
            style.configure("Lyric.Treeview", background="#141414", foreground="#ffffff", fieldbackground="#141414")
            self.root.configure(bg="#0a0a0a")
            if hasattr(self, 'progress_canvas'):
                self.progress_canvas.configure(bg="#222222", highlightbackground="#333333")
            if hasattr(self, 'lyric_tree'):
                self.lyric_tree.configure(style="Lyric.Treeview")
                self.lyric_tree.tag_configure("normal", foreground="#b0b0b0")
                self.lyric_tree.tag_configure("empty", foreground="#666666")
                self.lyric_tree.tag_configure("playing", foreground="#00ff00")
        else:
            style.configure("TFrame", background="#f0f0f0")
            style.configure("TLabel", background="#f0f0f0", foreground="#000000")
            style.configure("TButton", background="#e0e0e0", foreground="#000000", font=("Microsoft YaHei", 10))
            style.configure("TLabelframe", background="#f0f0f0", foreground="#000000")
            style.configure("TLabelframe.Label", background="#f0f0f0", foreground="#000000")
            style.configure("Treeview", background="#ffffff", foreground="#000000", fieldbackground="#ffffff")
            style.configure("Treeview.Heading", background="#e0e0e0", foreground="#000000")
            style.configure("TEntry", fieldbackground="#ffffff", foreground="#000000")
            style.configure("TCombobox", fieldbackground="#ffffff", background="#e0e0e0",
                            foreground="#000000", arrowcolor="#000000")
            style.map("TCombobox", fieldbackground=[("readonly", "#ffffff")],
                      foreground=[("readonly", "#000000")])
            style.configure("TCheckbutton", background="#f0f0f0", foreground="#000000")
            style.configure("TProgressbar", background="#4CAF50", troughcolor="#e0e0e0")
            style.configure("Horizontal.TScale", background="#4CAF50", troughcolor="#e0e0e0",
                            bordercolor="#cccccc", lightcolor="#ffffff", darkcolor="#cccccc")
            style.configure("Lyric.Treeview", background="#f5f5f5", foreground="#000000", fieldbackground="#f5f5f5")
            self.root.configure(bg="#f0f0f0")
            if hasattr(self, 'progress_canvas'):
                self.progress_canvas.configure(bg="#e0e0e0", highlightbackground="#cccccc")
            if hasattr(self, 'lyric_tree'):
                self.lyric_tree.configure(style="Lyric.Treeview")
                self.lyric_tree.tag_configure("normal", foreground="#333333")
                self.lyric_tree.tag_configure("empty", foreground="#9e9e9e")
                self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color)
        
        # 歌曲列表标签跟随主题（试听/免费/本地）
        self._configure_song_tree_tags()

        # 刷新进度条显示（如果已创建）
        if hasattr(self, 'progress_canvas'):
            self._update_progress_bar()
        
        # 更新状态栏颜色
        if hasattr(self, 'status_var') and hasattr(self, '_status_bar_widget'):
            if theme == "dark":
                self._status_bar_widget.configure(bg="#2d2d2d", fg="#ffffff")
            elif theme == "qqmusic":
                self._status_bar_widget.configure(bg="#0a0a0a", fg="#00bfff")
            else:
                self._status_bar_widget.configure(bg="#4CAF50", fg="white")

        # 完整版下载窗口已打开时，同步窗口底色
        fv_win = getattr(self, '_fv_window', None)
        if fv_win is not None:
            try:
                if fv_win.winfo_exists():
                    fv_win.configure(bg={"dark": "#2d2d2d", "qqmusic": "#0a0a0a"}.get(theme, "#f0f0f0"))
            except Exception:
                pass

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
        """窗口关闭时保存历史，并清理临时下载文件（只保留 download 里正式下载的歌曲）"""
        self._save_history()
        self._save_config()
        # 停止播放
        self.stop_flag = True
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
            pygame.mixer.quit()
        try:
            self._cleanup_all_temp_files()
        except Exception as e:
            print(f"退出清理临时文件失败: {e}")
        self.root.destroy()
        
    def _set_window_icon(self):
        """设置窗口标题栏和任务栏图标。"""
        icon_path = os.path.join(APP_DIR, "music_player.ico")
        if not os.path.exists(icon_path):
            return
        try:
            self.root.iconbitmap(icon_path)
        except Exception as e:
            print(f"设置窗口图标失败: {e}")

    def _setup_ui(self):
        self._set_window_icon()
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
        if self.current_theme == "dark":
            _theme_icon = "🌙"
        elif self.current_theme == "qqmusic":
            _theme_icon = "🎵"
        else:
            _theme_icon = "☀️"
        self.theme_var = tk.StringVar(value=_theme_icon)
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
        
        # 本地歌曲排序状态与下拉菜单（放在标题行，不挤占底部控制栏）
        self.local_sort_key = "name"
        self.local_sort_reverse = False
        self.local_sort_var = tk.StringVar(value=self.local_sort_key)
        self.local_sort_reverse_var = tk.BooleanVar(value=self.local_sort_reverse)
        self.sort_menu = tk.Menu(self.root, tearoff=0)
        for key, menu_label, _short, _default in LOCAL_SORT_OPTIONS:
            self.sort_menu.add_radiobutton(label=menu_label, variable=self.local_sort_var, value=key,
                                           command=lambda k=key: self._sort_local_songs(k))
        self.sort_menu.add_separator()
        self.sort_menu.add_checkbutton(label="降序（取消为升序）", variable=self.local_sort_reverse_var,
                                       command=self._toggle_local_sort_order)

        title_frame = ttk.Frame(self._left_frame)
        title_frame.pack(fill=tk.X)
        self.result_title_var = tk.StringVar(value="最新流行歌曲")
        self.result_title_label = ttk.Label(title_frame, textvariable=self.result_title_var, 
                                            font=("Microsoft YaHei", 12, "bold"))
        self.result_title_label.pack(side=tk.LEFT, anchor=tk.W)
        self.sort_btn = ttk.Button(title_frame, text="排序", command=self._show_sort_menu, width=15)
        self.sort_btn.pack(side=tk.RIGHT, padx=(5, 0))
        self._update_sort_control()
        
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
        
        # 绑定单击、双击与右键菜单
        self.song_tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.song_tree.bind("<Double-Button-1>", self._on_tree_double_click)
        self.song_context_menu = tk.Menu(self.root, tearoff=0)
        self.song_context_menu.add_command(label="▶ 播放选中歌曲", command=self._play_selected_song)
        self.song_context_menu.add_command(label="🎵 下载完整版 (musicdl)", command=self._download_full_selected)
        self.song_context_menu.add_command(label="💾 下载MP3（当前播放）", command=self._download_current_song)
        self.song_tree.bind("<Button-3>", self._on_song_right_click)
        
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

        # 用 musicdl 从其他音源补全试听歌曲的完整音频
        self.full_download_btn = ttk.Button(control_frame, text="🎵 完整版", command=self._open_full_version_window)
        self.full_download_btn.pack(side=tk.LEFT, padx=5)
        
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
        self._floating_update_id = None
        self.floating_dragging = False
        self.floating_drag_start_x = 0
        self.floating_drag_start_y = 0
        # 注意：不要在这里设置 floating_lyric_pos = None，因为 _load_config 已经加载了保存的位置
        if not hasattr(self, 'floating_lyric_pos'):
            self.floating_lyric_pos = None
        
        # 绑定全局热键（Ctrl+F10/F11/F12，即使窗口隐藏也能响应）
        self._setup_global_hotkeys()
    
    def _setup_global_hotkeys(self):
        """设置全局热键（回调先入队，再由 Tk 主线程执行）"""
        try:
            # keyboard 库的回调运行在独立线程，直接操作 Tk 控件会间歇失效
            for combo, handler in (
                ("ctrl+f7", self._on_f7),
                ("ctrl+f8", self._on_f8),
                ("ctrl+f10", self._on_f10),
                ("ctrl+f11", self._on_f11),
                ("ctrl+f12", self._on_f12),
            ):
                keyboard.add_hotkey(combo, lambda h=handler: self._hotkey_queue.put(h))
            print("全局热键已注册: Ctrl+F7(上一首)/F8(下一首)/F10(停止隐藏)/F11(显示)/F12(浮动歌词)")
        except Exception as e:
            print(f"注册全局热键失败: {e}")

    def _process_hotkey_queue(self):
        """在 Tk 主线程里处理全局热键请求。"""
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            while True:
                handler = self._hotkey_queue.get_nowait()
                try:
                    handler()
                except Exception as e:
                    print(f"执行热键动作失败: {e}")
        except queue.Empty:
            pass
        self.root.after(50, self._process_hotkey_queue)
        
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

        # 关键词搜索结果：沿用原关键词翻页，不退回热门歌曲
        if "搜索结果" in title and getattr(self, "current_search_keyword", ""):
            self.current_page += 1
            self._update_page_display()
            self._search(self.current_search_keyword, self.current_page)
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

        if "搜索结果" in title and getattr(self, "current_search_keyword", ""):
            if self.current_page > 0:
                self.current_page -= 1
                self._update_page_display()
                self._search(self.current_search_keyword, self.current_page)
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
            if lyrics:
                self.lyric_tree.insert("", tk.END, text=lyrics, tags=("normal",))
        elif isinstance(lyrics, list):
            self.current_lyrics = lyrics
            for time_sec, text in lyrics:
                self.lyric_tree.insert("", tk.END, text=text, tags=("normal",))

        # 空歌词时给出提示，避免右侧大片空白
        if not self.lyric_tree.get_children():
            self.lyric_tree.insert("", tk.END, text="播放歌曲后，歌词会显示在这里", tags=("empty",))

        if self.current_theme == "dark":
            normal_fg, empty_fg = "#ffffff", "#777777"
        elif self.current_theme == "qqmusic":
            normal_fg, empty_fg = "#b0b0b0", "#666666"
        else:
            normal_fg, empty_fg = "#333333", "#9e9e9e"
        self.lyric_tree.tag_configure("normal", foreground=normal_fg, font=("Microsoft YaHei", 11))
        self.lyric_tree.tag_configure("empty", foreground=empty_fg, font=("Microsoft YaHei", 10, "italic"))
        self.lyric_tree.tag_configure("playing", foreground=self._current_playing_color, font=("Microsoft YaHei", 15, "bold"))
        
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
        self.root.after(0, lambda: self.status_var.set(
            self._preview_status_text(f"搜索到 {len(song_list)} 首歌曲", song_list)))
    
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
                        
                        # 根据 fee 预判试听（VIP / 无版权只能试听片段）
                        is_preview = _preview_from_meta(song, fee=song.get("fee", 0))
                        
                        display_text = f"{song_name} - {artist_name}{duration_text}"
                        if is_preview:
                            display_text += " [试听]"
                        
                        all_songs.append({
                            "name": song_name,
                            "artist": artist_name,
                            "id": song_id,
                            "display": display_text,
                            "is_preview": is_preview,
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
                            
                            # 预判试听（会员/付费歌曲通常只能试听片段）
                            is_preview = _preview_from_meta(song)
                            
                            display_text = f"{song_name} - {artist_name}{duration_text}"
                            if is_preview:
                                display_text += " [试听]"
                            
                            all_songs.append({
                                "name": song_name,
                                "artist": artist_name,
                                "id": song_id,
                                "display": display_text,
                                "is_preview": is_preview,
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
                            
                            # 预判试听（会员/付费歌曲通常只能试听片段）
                            is_preview = _preview_from_meta(song)
                            
                            display_text = f"{song_name} - {artist_name}{duration_text}"
                            if is_preview:
                                display_text += " [试听]"
                            
                            all_songs.append({
                                "name": song_name,
                                "artist": artist_name,
                                "id": song_id,
                                "display": display_text,
                                "is_preview": is_preview,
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
            self._ensure_preview_mark(song)
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        self._configure_song_tree_tags()
        
    def _display_search_results(self, song_list, title="搜索结果"):
        """显示搜索结果列表"""
        self.songs = song_list
        self.auto_play_index = 0
        self.delete_btn.config(state=tk.DISABLED)
        self.result_title_var.set(title)
        
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview
        for song in song_list:
            self._ensure_preview_mark(song)
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        self._configure_song_tree_tags()
        
        self.status_var.set(self._preview_status_text(f"已加载 {len(song_list)} 首歌曲", song_list))
    
    def _update_song_display(self):
        """更新当前歌曲列表的显示（标记试听歌曲）"""
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview
        for song in self.songs:
            self._ensure_preview_mark(song)
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        self._configure_song_tree_tags()
            
    def _toggle_theme(self):
        """切换主题：光明 -> 黑暗 -> 千千静听 -> 光明"""
        if self.current_theme == "light":
            new_theme = "dark"
        elif self.current_theme == "dark":
            new_theme = "qqmusic"
        else:
            new_theme = "light"
        self._apply_theme(new_theme)
        if new_theme == "dark":
            self.theme_var.set("🌙")
        elif new_theme == "qqmusic":
            self.theme_var.set("🎵")
        else:
            self.theme_var.set("☀️")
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
        
    def _search(self, keyword=None, page=0):
        """搜索网络歌曲；page>0 时用于翻页。"""
        if keyword is None:
            keyword = self.search_var.get().strip()
        else:
            keyword = str(keyword).strip()
        if not keyword:
            messagebox.showwarning("提示", "请输入搜索关键词")
            return

        # 检查缓存（按关键词+页码）
        cache_key = (keyword, page)
        if cache_key in self.search_results:
            self._display_results(keyword, self.search_results[cache_key], page)
            return

        self.current_page = page
        hint = f"正在搜索: {keyword}..." if page == 0 else f"正在搜索: {keyword} 第 {page + 1} 页..."
        self.status_var.set(hint)
        self.search_btn.config(state=tk.DISABLED)

        # 在后台线程中搜索
        threading.Thread(target=self._do_search, args=(keyword, page), daemon=True).start()
        
    def _display_results(self, keyword, songs, page=0):
        """显示搜索结果"""
        self.songs = songs
        self.delete_btn.config(state=tk.DISABLED)
        
        # 清空Treeview
        for item in self.song_tree.get_children():
            self.song_tree.delete(item)
        
        # 添加歌曲到Treeview，设置不同颜色标签
        for i, song in enumerate(songs):
            self._ensure_preview_mark(song)
            tag = "preview" if song.get("is_preview") else "free"
            self.song_tree.insert("", tk.END, text=song["display"], tags=(tag,))
        
        # 配置标签颜色（根据主题）
        self._configure_song_tree_tags()
        
        self.auto_play_index = 0
        self.current_page = page
        self.current_search_keyword = keyword
        self.current_search_page = page
        self.result_title_var.set("搜索结果")
        self.current_keyword_var.set(f"搜索: {keyword}")
        self._update_page_display()
        page_hint = "" if page == 0 else f"（第 {page + 1} 页）"
        self.status_var.set(self._preview_status_text(f"找到 {len(songs)} 首歌曲{page_hint}", songs))
        
    def _do_search(self, keyword, page=0):
        """搜索关键词；网易云失败或无结果时自动回退到百度/QQ音乐。"""
        search_url = "https://music.163.com/api/search/get/web"
        params = {
            "s": keyword,
            "type": 1,
            "offset": page * 20,
            "total": "true",
            "limit": 20
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/"
        }

        song_list = []
        source_name = "网易云音乐"

        try:
            response = requests.get(search_url, params=params, headers=headers, timeout=10)
            data = response.json()
            if data.get("code") == 200 and data.get("result"):
                for song in data["result"].get("songs", []):
                    name = song.get("name", "未知")
                    artists = ", ".join([a.get("name", "未知") for a in song.get("artists", [])])
                    duration_sec = (song.get("duration") or 0) // 1000
                    is_preview = _preview_from_meta(song, fee=song.get("fee", 0))  # VIP / 数字专辑 / 无版权，只能试听
                    display = f"{name} - {artists} ({duration_sec // 60}:{duration_sec % 60:02d})"
                    if is_preview:
                        display += " [试听]"
                    song_list.append({
                        "name": name,
                        "artist": artists,
                        "id": song.get("id"),
                        "display": display,
                        "is_preview": is_preview,
                        "duration": duration_sec,
                        "source": "netease"
                    })
        except Exception as e:
            print(f"网易云搜索失败，尝试备用源: {e}")

        # 网易云失败或无结果时，按同一关键词依次尝试备用源
        if not song_list:
            for name, func in (("百度音乐", self._search_baidu_music),
                               ("QQ音乐", self._search_qq_music)):
                try:
                    fallback = func([keyword], page)
                except Exception as e:
                    print(f"{name}搜索失败: {e}")
                    continue
                if fallback:
                    song_list = fallback[:20]
                    source_name = name
                    break

        if not song_list:
            msg = "未找到相关歌曲" if page == 0 else f"未找到相关歌曲（第 {page + 1} 页）"
            self.root.after(0, lambda text=msg: self.status_var.set(text))
            self.root.after(0, lambda: self.search_btn.config(state=tk.NORMAL))
            return

        self.search_results[(keyword, page)] = song_list
        if page == 0:
            self.root.after(0, lambda: self._add_to_history(keyword))
        self.root.after(0, lambda: self._display_results(keyword, song_list, page))
        page_hint = "" if page == 0 else f"，第 {page + 1} 页"
        status = f"找到 {len(song_list)} 首歌曲（来自{source_name}）{page_hint}"
        self.root.after(0, lambda text=status: self.status_var.set(text))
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
                hint = "  [试听，可点「🎵 完整版」或右键下载完整音频]" if song.get("is_preview") else ""
                self.status_var.set(f"已选择: {song['name']} - {song['artist']}{hint}")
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

    @staticmethod
    def _probe_duration(path):
        """读取音频时长（秒），失败返回 0。"""
        try:
            from mutagen import File as MutagenFile
            audio = MutagenFile(path)
            if audio is not None and getattr(audio, "info", None) is not None:
                return float(audio.info.length)
        except Exception:
            pass
        return 0.0

    def _lrc_text_for_song(self, song):
        """后台线程中同步抓取指定歌曲的 LRC 文本（复用现有纯网络方法），失败返回空串。"""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        name = song.get("name") or ""
        artist = song.get("artist") or ""
        try:
            lrc = None
            if song.get("id"):
                lrc = self._try_get_lyric_by_id(song.get("id"), headers)
            if not lrc:
                for query in (f"{name} {artist}", name, f"{artist} {name}"):
                    if not query.strip():
                        continue
                    lrc = self._search_and_get_lyric_exact_match(query, name, artist, headers, limit=5)
                    if lrc:
                        break
            return lrc or ""
        except Exception as e:
            print(f"获取歌词失败: {e}")
            return ""

    def _download_full_with_musicdl_async(self, song, save_dir=None, safe_name=None,
                                          allow_switch_play=False):
        """用 musicdl 多源搜索并下载完整版 MP3（针对试听歌曲从别的音源补全）。

        后台线程执行；所有 UI 操作一律通过 root.after 回到主线程。
        会自动跳过仍为试听片段（<60s 或远短于期望时长）的结果，逐个尝试候选。
        """
        if not MUSICDL_AVAILABLE:
            self.root.after(0, lambda: messagebox.showinfo(
                "musicdl 未安装",
                "未检测到 musicdl，无法下载完整版。\n\n请在命令行执行：\n"
                "    pip install musicdl\n\n然后重启程序即可使用。"))
            return

        song_name = song.get("name", "")
        artist = song.get("artist", "")
        if safe_name is None:
            safe_name = _make_song_dir_name(song_name, artist)
        if save_dir is None:
            save_dir = os.path.join(APP_DIR, "download", safe_name)
        os.makedirs(save_dir, exist_ok=True)
        dl_dir = TEMP_DL_DIR
        os.makedirs(dl_dir, exist_ok=True)
        search_query = f"{song_name} {artist}".strip()
        expected_duration = int(song.get("duration") or 0)

        self.root.after(0, lambda: self.status_var.set(
            f"🔎 musicdl 正在多源搜索完整版：{song_name} - {artist}"))
        self.root.after(0, self._set_full_download_busy, True)

        def _bg():
            try:
                # 全部默认音源统一落到 musicdl_downloads，避免散落到 musicdl_outputs
                sources = ['MiguMusicClient', 'NeteaseMusicClient', 'QQMusicClient',
                           'KuwoMusicClient', 'QianqianMusicClient']
                client = MusicDlClient(
                    music_sources=sources,
                    init_music_clients_cfg={src: {'work_dir': dl_dir} for src in sources},
                )
                results = client.search(keyword=search_query) or {}
                all_songs = []
                for _src, lst in results.items():
                    for s in (lst or []):
                        all_songs.append(s)
                if not all_songs:
                    self.root.after(0, lambda: messagebox.showinfo(
                        "下载结果", f"musicdl 未找到《{song_name} - {artist}》的可下载完整版，"
                                   "可换个关键词搜索后再试。"))
                    self.root.after(0, self._set_full_download_busy, False)
                    return

                target_artist = (artist or "").lower().strip()

                def _artist_of(s):
                    return (getattr(s, 'singers', '') or getattr(s, 'artist', '') or '').lower().strip()

                def _rank(s):
                    a = _artist_of(s)
                    matched = bool(target_artist) and (target_artist in a or a in target_artist)
                    is_mp3 = (getattr(s, 'ext', '') or '').lower().lstrip('.') == 'mp3'
                    return (0 if matched else 1, 0 if is_mp3 else 1)

                candidates = sorted(all_songs, key=_rank)[:8]

                final_audio_path = None
                duration = 0.0
                for cand in candidates:
                    try:
                        downloaded = client.download(song_infos=[cand]) or []
                    except Exception as e:
                        print(f"musicdl 候选下载失败: {e}")
                        continue
                    for d in downloaded:
                        save_path = getattr(d, 'save_path', None)
                        if not save_path or not os.path.exists(save_path):
                            continue
                        duration = self._probe_duration(save_path)
                        too_short = (
                            (duration > 0 and duration < 60)
                            or (expected_duration > 60 and 0 < duration < expected_duration * 0.6)
                        )
                        if too_short:
                            print(f"musicdl 结果仍疑似试听({duration:.1f}s)，尝试下一候选: {save_path}")
                            continue
                        import shutil
                        ext = os.path.splitext(save_path)[1].lower() or '.mp3'
                        # 无损格式（flac/ape 等）保留原扩展名，不做转码
                        if ext not in AUDIO_EXTS:
                            ext = '.mp3'
                        final_audio_path = os.path.join(save_dir, f"{safe_name}{ext}")
                        shutil.copy2(save_path, final_audio_path)
                        break
                    if final_audio_path:
                        break

                if not final_audio_path:
                    self.root.after(0, lambda: messagebox.showwarning(
                        "下载结果", "musicdl 找到的资源均为试听片段或下载失败，未保存文件。\n"
                                   "可换关键词搜索后再试。"))
                    self.root.after(0, self._set_full_download_busy, False)
                    return

                ext = os.path.splitext(final_audio_path)[1].lower()
                if duration <= 0:
                    duration = self._probe_duration(final_audio_path)

                # 歌词按「目标歌曲」单独抓取，不再误用当前播放歌曲的歌词
                lrc_text = self._lrc_text_for_song(song)
                lrc_path = os.path.join(save_dir, f"{safe_name}.lrc")
                try:
                    with open(lrc_path, "w", encoding="utf-8") as f:
                        f.write(lrc_text or "")
                except Exception as e:
                    print(f"保存歌词失败: {e}")

                try:
                    _db_upsert_downloaded_song(song, safe_name, ext,
                                               duration=duration, source="musicdl")
                except Exception as e:
                    print(f"保存元数据到 SQLite 失败: {e}")

                # 清除试听标记
                song["is_preview"] = False
                song["display"] = (song.get("display") or "").replace(" [试听]", "")

                def _on_done():
                    self._set_full_download_busy(False)
                    self._update_song_display()
                    self._refresh_local_view_if_active()
                    self.status_var.set(f"✅ 完整版已下载：{safe_name}（{duration:.0f}秒）")
                    if allow_switch_play and self.current_song is song:
                        if messagebox.askyesno(
                            "下载完成",
                            f"完整版已下载完成！\n\n歌曲：{song_name} - {artist}\n"
                            f"时长：{duration:.0f} 秒\n\n是否立即切换到完整版播放？"
                        ):
                            self._switch_to_full_audio(final_audio_path, song)
                    else:
                        messagebox.showinfo(
                            "下载完成",
                            f"完整版已保存到：\n{final_audio_path}\n\n"
                            f"时长：{duration:.0f} 秒\n"
                            f"歌词：{'已自动匹配' if lrc_text else '未找到，可稍后在本地歌曲里搜索'}"
                        )

                self.root.after(0, _on_done)
            except Exception as e:
                import traceback
                traceback.print_exc()
                self.root.after(0, lambda: messagebox.showerror("下载失败", f"musicdl 下载出错：{e}"))
                self.root.after(0, self._set_full_download_busy, False)

        threading.Thread(target=_bg, daemon=True).start()

    def _set_full_download_busy(self, busy):
        """下载期间禁用完整版按钮，避免重复触发。"""
        btn = getattr(self, "full_download_btn", None)
        if btn is not None:
            try:
                btn.config(state=tk.DISABLED if busy else tk.NORMAL)
            except tk.TclError:
                pass

    def _switch_to_full_audio(self, audio_path, song):
        """把当前播放切换到刚下载的完整版音频。"""
        try:
            pygame.mixer.music.stop()
            pygame.mixer.music.load(audio_path)
            self.current_temp_file = audio_path
            self.music_duration = self._probe_duration(audio_path) or 180
            song["is_preview"] = False
            self._update_song_display()
            self.play_start_time = time_module.time()
            pygame.mixer.music.play()
            self.status_var.set("🔄 已切换到完整版音频")
        except Exception as e:
            print(f"切换到完整版播放失败: {e}")
            self.status_var.set("⚠️ 切换播放失败，请手动从本地歌曲列表选择")

    # ================= 完整版搜索下载窗口 =================
    @staticmethod
    def _fv_attr(obj, key, default=""):
        """兼容 dict / SongInfo 对象两种结果结构，安全取值。"""
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default) if hasattr(obj, key) else default

    @staticmethod
    def _fv_size_mb(text):
        """把 "12.52 MB" 之类的体积文本解析成 MB 数值。"""
        try:
            return float(str(text).split()[0])
        except Exception:
            return 0.0

    @staticmethod
    def _fv_dur_secs(text):
        """把 "00:05:28" / "05:28" 之类的时长文本解析成秒。"""
        parts = str(text).strip().split(":")
        try:
            nums = [int(float(p)) for p in parts if p != ""]
        except Exception:
            return 0
        secs = 0
        for n in nums:
            secs = secs * 60 + n
        return secs

    def _open_full_version_window(self):
        """点击「🎵 完整版」：打开搜索下载窗口，默认带入当前播放歌曲。"""
        if not MUSICDL_AVAILABLE:
            messagebox.showinfo(
                "musicdl 未安装",
                "未检测到 musicdl，无法下载完整版。\n\n请在命令行执行：\n"
                "    pip install musicdl\n\n然后重启程序即可使用。")
            return

        existing = getattr(self, "_fv_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_force()
            return

        # 默认关键词：优先当前播放歌曲，其次列表选中歌曲
        keyword = ""
        cur = getattr(self, "current_song", None)
        if cur:
            keyword = f"{cur.get('name', '')} {cur.get('artist', '')}".strip()
        if not keyword:
            selection = self.song_tree.selection()
            if selection:
                idx = int(self.song_tree.index(selection[0]))
                if 0 <= idx < len(self.songs):
                    s = self.songs[idx]
                    keyword = f"{s.get('name', '')} {s.get('artist', '')}".strip()

        theme = getattr(self, "current_theme", "light")
        if theme == "dark":
            bg = "#2d2d2d"
        elif theme == "qqmusic":
            bg = "#0a0a0a"
        else:
            bg = "#f0f0f0"

        win = tk.Toplevel(self.root)
        self._fv_window = win
        win.title("🎵 完整版下载")
        win.transient(self.root)
        win.configure(bg=bg)
        win.minsize(900, 540)
        win.protocol("WM_DELETE_WINDOW", self._fv_close)

        self._fv_keyword_var = tk.StringVar(value=keyword)
        self._fv_scope_var = tk.StringVar(value="勾选")
        self._fv_status_var = tk.StringVar(value="输入歌名或歌手后点击搜索")
        self._fv_songs = {}
        self._fv_pool = []
        self._fv_clients = {}
        self._fv_source_vars = []
        self._fv_pending = set()
        self._fv_search_token = 0
        self._fv_row_seq = 0

        # 搜索行
        search_row = ttk.Frame(win, padding=(12, 10, 12, 4))
        search_row.pack(fill=tk.X)
        ttk.Label(search_row, text="搜索:").pack(side=tk.LEFT, padx=(0, 6))
        entry = ttk.Entry(search_row, textvariable=self._fv_keyword_var)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        entry.bind("<Return>", lambda e: self._fv_start_search())
        self._fv_search_btn = ttk.Button(search_row, text="🔎 搜索", command=self._fv_start_search)
        self._fv_search_btn.pack(side=tk.LEFT)

        # 音源选择行
        src_row = ttk.Frame(win, padding=(12, 2, 12, 4))
        src_row.pack(fill=tk.X)
        ttk.Label(src_row, text="音源:").pack(side=tk.LEFT, padx=(0, 6))
        for cn in MUSICDL_SOURCE_MAP.keys():
            var = tk.BooleanVar(value=True)
            cb = ttk.Checkbutton(src_row, text=cn, variable=var)
            cb.pack(side=tk.LEFT, padx=3)
            self._fv_source_vars.append((cn, MUSICDL_SOURCE_MAP[cn], var))

        # 操作行
        op_row = ttk.Frame(win, padding=(12, 2, 12, 6))
        op_row.pack(fill=tk.X)
        ttk.Label(op_row, text="下载范围:").pack(side=tk.LEFT, padx=(0, 4))
        scope = ttk.Combobox(op_row, textvariable=self._fv_scope_var, width=8,
                             values=["勾选", "全选", "未勾选"], state="readonly")
        scope.pack(side=tk.LEFT)
        self._fv_download_btn = ttk.Button(op_row, text="⬇️ 下载选中内容", command=self._fv_download)
        self._fv_download_btn.pack(side=tk.RIGHT)

        # 右侧试听检查面板：下载后确认是否为完整音频
        self._fv_results = []
        self._fv_preview_path = None
        self._fv_preview_len = 0.0
        self._fv_preview_base = 0.0
        self._fv_preview_expected = 0
        self._fv_preview_playing = False
        self._fv_preview_owns_mixer = False
        self._fv_preview_dragging = False
        self._fv_preview_loading_scale = False
        self._fv_preview_timer = None

        preview = ttk.LabelFrame(win, text="🎧 试听检查", padding=(10, 8), width=320)
        preview.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 12), pady=(0, 6))
        preview.pack_propagate(False)
        self._fv_preview_frame = preview

        ttk.Label(preview, text="已下载结果:").pack(anchor="w")
        self._fv_preview_combo_var = tk.StringVar(value="暂无下载结果")
        self._fv_preview_combo = ttk.Combobox(preview, textvariable=self._fv_preview_combo_var,
                                              values=[], state="readonly")
        self._fv_preview_combo.pack(fill=tk.X, pady=(2, 8))
        self._fv_preview_combo.bind("<<ComboboxSelected>>", self._fv_preview_on_pick)

        self._fv_preview_title_var = tk.StringVar(value="下载完成后可在此试听")
        ttk.Label(preview, textvariable=self._fv_preview_title_var,
                  wraplength=280, justify=tk.LEFT,
                  font=("Microsoft YaHei", 10, "bold")).pack(anchor="w")

        self._fv_preview_info_var = tk.StringVar(value="—")
        ttk.Label(preview, textvariable=self._fv_preview_info_var,
                  wraplength=280, justify=tk.LEFT).pack(anchor="w", pady=(6, 8))

        self._fv_preview_scale = ttk.Scale(preview, from_=0, to=100, orient=tk.HORIZONTAL,
                                           command=self._fv_preview_on_scale)
        self._fv_preview_scale.pack(fill=tk.X)
        self._fv_preview_scale.bind("<ButtonPress-1>", self._fv_preview_scale_press)
        self._fv_preview_scale.bind("<ButtonRelease-1>", self._fv_preview_scale_release)

        self._fv_preview_time_var = tk.StringVar(value="00:00 / 00:00")
        ttk.Label(preview, textvariable=self._fv_preview_time_var).pack(anchor="w", pady=(2, 8))

        preview_btns = ttk.Frame(preview)
        preview_btns.pack(fill=tk.X)
        self._fv_preview_btn = ttk.Button(preview_btns, text="▶ 播放", command=self._fv_preview_toggle)
        self._fv_preview_btn.pack(side=tk.LEFT)
        ttk.Button(preview_btns, text="⏹ 停止", command=self._fv_preview_stop).pack(side=tk.LEFT, padx=4)
        ttk.Button(preview_btns, text="🔁 重播", command=self._fv_preview_replay).pack(side=tk.LEFT)

        self._fv_preview_del_btn = ttk.Button(preview, text="🗑 删除当前下载",
                                              command=self._fv_preview_delete, state=tk.DISABLED)
        self._fv_preview_del_btn.pack(fill=tk.X, pady=(8, 0))

        ttk.Label(preview, text="拖动进度条可跳到任意位置，用来确认音频是否完整。",
                  wraplength=280, justify=tk.LEFT).pack(anchor="w", pady=(10, 0))
        ttk.Label(preview, text="不需要的下载可点「🗑 删除当前下载」，文件与目录会一并清除。",
                  wraplength=280, justify=tk.LEFT).pack(anchor="w", pady=(4, 0))

        # 结果表格
        table_frame = ttk.Frame(win, padding=(12, 0, 12, 6))
        table_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("sel", "name", "artist", "album", "fmt", "size", "dur", "source")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="extended")
        self._fv_tree = tree
        headings = {
            "sel": "选择", "name": "歌曲名", "artist": "歌手", "album": "专辑",
            "fmt": "格式", "size": "大小", "dur": "时长", "source": "来源",
        }
        widths = {"sel": 44, "name": 186, "artist": 106, "album": 116,
                  "fmt": 50, "size": 72, "dur": 58, "source": 70}
        for col in columns:
            tree.heading(col, text=headings[col], anchor="center")
            tree.column(col, width=widths[col],
                        anchor="w" if col in ("name", "artist", "album") else "center",
                        stretch=(col in ("name", "album")))
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        xs = ttk.Scrollbar(table_frame, orient="horizontal", command=tree.xview)
        xs.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        tree.configure(yscrollcommand=sb.set, xscrollcommand=xs.set)
        tree.bind("<Button-1>", self._fv_on_click)
        tree.bind("<Double-Button-1>", self._fv_on_double_click)

        # 底部状态 + 进度
        bottom = ttk.Frame(win, padding=(12, 0, 12, 10))
        bottom.pack(fill=tk.X, side=tk.BOTTOM)
        self._fv_progress = ttk.Progressbar(bottom, mode="indeterminate")
        self._fv_progress.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(bottom, textvariable=self._fv_status_var).pack(anchor="w")
        ttk.Label(bottom,
                  text="💡 下载完成可直接播放；关闭窗口后点主界面「📁 本地歌曲」也能再次播放。").pack(anchor="w")

        self._center_window(win, 1080, 640)

        if keyword:
            win.after(120, self._fv_start_search)

    def _fv_close(self):
        """关闭完整版下载窗口。"""
        self._fv_preview_stop(quiet=True)
        win = getattr(self, "_fv_window", None)
        if win is not None and win.winfo_exists():
            try:
                self._fv_progress.stop()
            except Exception:
                pass
            win.destroy()
        self._fv_window = None

    # ---------------- 试听检查面板 ----------------

    @staticmethod
    def _fv_fmt_time(secs):
        secs = max(0, int(secs or 0))
        return f"{secs // 60:02d}:{secs % 60:02d}"

    def _fv_preview_set_results(self, results):
        """下载完成后把结果填入试听面板，并自动载入第一首。"""
        self._fv_results = list(results or [])
        if not hasattr(self, "_fv_preview_combo"):
            return
        if hasattr(self, "_fv_preview_del_btn"):
            self._fv_preview_del_btn.config(
                state=tk.NORMAL if self._fv_results else tk.DISABLED)
        labels = [f"{r.get('name', '')} - {r.get('artist', '')}" for r in self._fv_results]
        self._fv_preview_combo.configure(values=labels)
        if not labels:
            self._fv_preview_combo_var.set("暂无下载结果")
            self._fv_preview_title_var.set("下载完成后可在此试听")
            self._fv_preview_info_var.set("—")
            self._fv_preview_path = None
            self._fv_preview_len = 0.0
            self._fv_preview_set_scale_max(0)
            return
        self._fv_preview_combo.current(0)
        self._fv_preview_load(self._fv_results[0])

    def _fv_remove_result(self, idx):
        """从试听面板的下载结果里移除一项，并自动切到相邻歌曲。"""
        if idx < 0 or idx >= len(self._fv_results):
            return
        del self._fv_results[idx]
        labels = [f"{r.get('name', '')} - {r.get('artist', '')}" for r in self._fv_results]
        self._fv_preview_combo.configure(values=labels)
        if hasattr(self, "_fv_preview_del_btn"):
            self._fv_preview_del_btn.config(
                state=tk.NORMAL if self._fv_results else tk.DISABLED)
        if not labels:
            self._fv_preview_set_results([])
            return
        nxt = min(idx, len(labels) - 1)
        self._fv_preview_combo.current(nxt)
        self._fv_preview_load(self._fv_results[nxt])

    def _fv_delete_files(self, item):
        """删除下载文件与歌词；目录内没有其他音频时连目录一起删掉。"""
        import shutil
        path = item.get("path")
        target_dir = item.get("dir")
        lrc = item.get("lrc")
        try:
            if lrc and os.path.exists(lrc):
                os.remove(lrc)
        except Exception as e:
            print(f"删除歌词失败: {e}")
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except Exception as e:
            return False, str(e)
        if target_dir and os.path.isdir(target_dir):
            try:
                left = [f for f in os.listdir(target_dir)
                        if f.lower().endswith(AUDIO_EXTS)]
                if left:
                    return True, None
                shutil.rmtree(target_dir)
            except Exception as e:
                return False, str(e)
        return True, None

    def _fv_preview_delete(self):
        """删除当前试听面板里选中的下载（文件 + 目录 + 本地歌曲记录）。"""
        if not self._fv_results:
            self._fv_status_var.set("当前没有可删除的下载结果")
            return
        idx = self._fv_preview_combo.current()
        if idx < 0 or idx >= len(self._fv_results):
            self._fv_status_var.set("请先在「已下载结果」中选择一首")
            return
        item = self._fv_results[idx]
        path = item.get("path")
        target_dir = item.get("dir")
        title = f"{item.get('name', '')} - {item.get('artist', '')}".strip(" -") or "未知歌曲"
        win = getattr(self, "_fv_window", None)
        if not messagebox.askyesno(
            "确认删除",
            f"确定要删除这首下载吗？\n\n{title}\n\n"
            f"将删除音频文件、歌词与所在目录，并移除本地歌曲记录，操作不可恢复。",
            parent=win,
        ):
            return

        # 正在试听或主界面正在播放同一文件时先停掉，避免文件被占用
        self._fv_preview_stop(quiet=True)
        try:
            cur = getattr(self, "current_song", None) or {}
            if cur.get("mp3_path") == path:
                self.stop_flag = True
                self._stop_progress_update()
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
                self.is_playing = False
                self.is_paused = False
                self._reset_progress()
                self.play_btn.config(text="▶ 播放")
        except Exception as e:
            print(f"停止播放失败: {e}")

        ok, err = self._fv_delete_files(item)
        if not ok:
            self._fv_status_var.set(f"❌ 删除失败：{err}")
            messagebox.showwarning("删除失败", f"{title}\n\n{err}", parent=win)
            return

        if target_dir:
            dir_name = os.path.basename(target_dir.rstrip(os.sep))
            if dir_name:
                try:
                    _db_delete_song(dir_name)
                except Exception as e:
                    print(f"删除数据库记录失败: {e}")
        try:
            self._refresh_local_view_if_active()
        except Exception as e:
            print(f"刷新本地列表失败: {e}")

        self._fv_remove_result(idx)
        self._fv_status_var.set(f"🗑 已删除「{title}」")

    def _fv_preview_set_scale_max(self, length):
        """重设进度条范围（避免触发回调覆盖状态）。"""
        self._fv_preview_loading_scale = True
        self._fv_preview_scale.configure(to=max(1.0, float(length or 0)))
        self._fv_preview_scale.set(0)
        self._fv_preview_loading_scale = False
        self._fv_preview_time_var.set(f"00:00 / {self._fv_fmt_time(length)}")

    def _fv_preview_on_pick(self, _event=None):
        idx = self._fv_preview_combo.current()
        if 0 <= idx < len(self._fv_results):
            self._fv_preview_load(self._fv_results[idx])

    def _fv_preview_load(self, item):
        """把某个下载结果载入试听面板（不自动播放）。"""
        self._fv_preview_stop(quiet=True)
        path = item.get("path")
        self._fv_preview_path = path
        self._fv_preview_expected = int(item.get("declared") or 0)
        title = f"{item.get('name', '')} - {item.get('artist', '')}".strip(" -")
        self._fv_preview_title_var.set(title or "未知歌曲")
        if not path or not os.path.exists(path):
            self._fv_preview_info_var.set("⚠ 文件不存在，无法试听")
            self._fv_preview_len = 0.0
            self._fv_preview_set_scale_max(0)
            return
        duration = float(item.get("duration") or 0)
        if duration <= 0:
            duration = float(self._probe_duration(path) or 0)
        self._fv_preview_len = duration
        try:
            size_mb = os.path.getsize(path) / (1024 * 1024)
        except OSError:
            size_mb = 0.0
        ext = os.path.splitext(path)[1].lstrip(".").upper() or "未知"
        info = [
            f"格式：{ext}    大小：{size_mb:.2f} MB",
            f"时长：{self._fv_fmt_time(duration)}（{duration:.0f} 秒）",
            f"来源：{item.get('source') or '未知'}",
            self._fv_preview_verdict(duration, self._fv_preview_expected),
        ]
        self._fv_preview_info_var.set("\n".join(info))
        self._fv_preview_set_scale_max(duration)
        self._fv_preview_btn.config(text="▶ 播放")

    def _fv_preview_verdict(self, duration, expected=0):
        """根据时长判断是否像完整音频（<60 秒或明显短于声明时长视为试听）。"""
        if duration <= 0:
            return "⚠ 读不到时长，无法判断是否完整"
        if duration < 60:
            return f"⚠ 只有 {duration:.0f} 秒，疑似试听片段"
        if expected > 60 and duration < expected * 0.6:
            return f"⚠ 比搜索结果声明时长（{expected} 秒）明显偏短，疑似不完整"
        return "✅ 时长正常，看起来是完整音频"

    def _fv_stop_main_playback(self):
        """试听前停掉主界面播放，避免与主窗口共用混音器冲突。"""
        try:
            self.stop_flag = True
            self._stop_progress_update()
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
            self.is_playing = False
            self.is_paused = False
            self._reset_progress()
            self.play_btn.config(text="▶ 播放")
        except Exception as e:
            print(f"停止主界面播放失败: {e}")

    def _fv_preview_toggle(self):
        if not self._fv_preview_path or not os.path.exists(self._fv_preview_path):
            self._fv_status_var.set("请先下载歌曲，再在右侧试听")
            return
        if self._fv_preview_playing:
            self._fv_preview_pause()
            return
        pos = float(self._fv_preview_scale.get() or 0)
        if self._fv_preview_len and pos >= self._fv_preview_len - 0.5:
            pos = 0.0
        self._fv_preview_play(pos)

    def _fv_preview_play(self, start_pos=0.0):
        """从指定位置开始试听（支持 mp3/ogg/flac 等格式跳转）。"""
        self._fv_stop_main_playback()
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists():
            return
        if self._fv_preview_timer:
            try:
                win.after_cancel(self._fv_preview_timer)
            except Exception:
                pass
            self._fv_preview_timer = None
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=4096)
            pygame.mixer.music.load(self._fv_preview_path)
        except Exception as e:
            self._fv_preview_info_var.set(f"⚠ 无法播放该文件：{e}")
            return
        pos = max(0.0, float(start_pos or 0.0))
        try:
            if pos > 0.05:
                pygame.mixer.music.play(start=pos)
            else:
                pygame.mixer.music.play()
        except Exception:
            # 部分格式不支持 play(start=)，退回“先播放再跳转”
            try:
                pygame.mixer.music.play()
                if pos > 0.05:
                    pygame.mixer.music.set_pos(pos)
            except Exception:
                try:
                    pygame.mixer.music.play()
                except Exception as e:
                    self._fv_preview_info_var.set(f"⚠ 播放失败：{e}")
                    return
                pos = 0.0
        self._fv_preview_base = pos
        self._fv_preview_playing = True
        self._fv_preview_owns_mixer = True
        self._fv_preview_btn.config(text="⏸ 暂停")
        self._fv_preview_set_pos(pos)
        self._fv_preview_timer = win.after(200, self._fv_preview_tick)

    def _fv_preview_pause(self):
        if not self._fv_preview_playing:
            return
        try:
            ms = pygame.mixer.music.get_pos() if pygame.mixer.get_init() else -1
        except Exception:
            ms = -1
        pos = self._fv_preview_base + (max(0, ms) / 1000.0 if ms >= 0 else 0.0)
        self._fv_preview_playing = False
        win = getattr(self, "_fv_window", None)
        if self._fv_preview_timer:
            try:
                (win or self.root).after_cancel(self._fv_preview_timer)
            except Exception:
                pass
            self._fv_preview_timer = None
        try:
            pygame.mixer.music.pause()
        except Exception:
            pass
        self._fv_preview_base = pos
        self._fv_preview_set_pos(pos)
        self._fv_preview_btn.config(text="▶ 播放")
        self._fv_status_var.set(f"⏸ 已暂停于 {self._fv_fmt_time(pos)}")

    def _fv_preview_stop(self, quiet=False):
        """停止试听并复位进度（quiet=True 时不更新界面，用于换歌/关窗）。"""
        self._fv_preview_playing = False
        if self._fv_preview_timer:
            try:
                (getattr(self, "_fv_window", None) or self.root).after_cancel(
                    self._fv_preview_timer)
            except Exception:
                pass
            self._fv_preview_timer = None
        if self._fv_preview_owns_mixer:
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
            except Exception:
                pass
            self._fv_preview_owns_mixer = False
        self._fv_preview_base = 0.0
        if hasattr(self, "_fv_preview_btn"):
            self._fv_preview_btn.config(text="▶ 播放")
        if not quiet and hasattr(self, "_fv_preview_scale"):
            self._fv_preview_set_scale_max(self._fv_preview_len)

    def _fv_preview_replay(self):
        if not self._fv_preview_path:
            return
        self._fv_preview_play(0.0)

    def _fv_preview_tick(self):
        """定时刷新进度条位置。"""
        self._fv_preview_timer = None
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists() or not self._fv_preview_playing:
            return
        if not pygame.mixer.get_init():
            return
        try:
            ms = pygame.mixer.music.get_pos()
        except Exception:
            ms = -1
        if ms < 0:
            self._fv_preview_playing = False
            self._fv_preview_btn.config(text="▶ 播放")
            self._fv_preview_set_pos(self._fv_preview_len)
            self._fv_status_var.set("🎧 试听到结尾，若时长正常说明是完整音频")
            return
        pos = self._fv_preview_base + ms / 1000.0
        if self._fv_preview_len and pos > self._fv_preview_len:
            pos = self._fv_preview_len
        self._fv_preview_set_pos(pos)
        self._fv_preview_timer = win.after(200, self._fv_preview_tick)

    def _fv_preview_set_pos(self, pos):
        """更新进度条与时间文本（拖动过程中不覆盖用户操作）。"""
        if self._fv_preview_dragging:
            return
        self._fv_preview_loading_scale = True
        self._fv_preview_scale.set(min(float(pos), max(1.0, self._fv_preview_len)))
        self._fv_preview_loading_scale = False
        self._fv_preview_time_var.set(
            f"{self._fv_fmt_time(pos)} / {self._fv_fmt_time(self._fv_preview_len)}")

    def _fv_preview_on_scale(self, value):
        """拖动进度条时只更新时间文本，松手后才真正跳转。"""
        if self._fv_preview_loading_scale:
            return
        try:
            pos = float(value)
        except Exception:
            return
        self._fv_preview_dragging = True
        self._fv_preview_time_var.set(
            f"{self._fv_fmt_time(pos)} / {self._fv_fmt_time(self._fv_preview_len)}")

    def _fv_preview_scale_press(self, _event=None):
        self._fv_preview_dragging = True

    def _fv_preview_scale_release(self, _event=None):
        self._fv_preview_dragging = False
        try:
            pos = float(self._fv_preview_scale.get())
        except Exception:
            return
        self._fv_preview_seek(pos)

    def _fv_preview_seek(self, pos):
        """跳到指定秒数，播放中则从新位置继续播放。"""
        if not self._fv_preview_path or not os.path.exists(self._fv_preview_path):
            return
        pos = max(0.0, min(float(pos), float(self._fv_preview_len or 0)))
        if self._fv_preview_playing:
            self._fv_preview_play(pos)
        else:
            self._fv_preview_base = pos
            self._fv_preview_set_pos(pos)
            self._fv_status_var.set(f"⏩ 已定位到 {self._fv_fmt_time(pos)}，点「▶ 播放」继续")

    def _fv_start_search(self):
        """在后台线程按关键词、所选音源搜索。"""
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists():
            return
        keyword = self._fv_keyword_var.get().strip()
        if not keyword:
            messagebox.showwarning("提示", "请输入要搜索的歌名或歌手", parent=win)
            return
        sources = [en for _cn, en, var in self._fv_source_vars if var.get()]
        if not sources:
            messagebox.showwarning("提示", "请至少选择一个音乐来源", parent=win)
            return

        self._fv_search_token += 1
        token = self._fv_search_token
        self._fv_clients = {}
        self._fv_pending = set(sources)
        self._fv_row_seq = 0
        for iid in self._fv_tree.get_children():
            self._fv_tree.delete(iid)
        self._fv_songs = {}
        self._fv_pool = []
        self._fv_search_btn.config(state=tk.DISABLED)
        self._fv_download_btn.config(state=tk.DISABLED)
        self._fv_progress.start(12)
        self._fv_status_var.set(f"🔎 正在搜索：{keyword}（各音源结果会陆续显示）...")
        threading.Thread(target=self._fv_search_worker,
                         args=(token, keyword, sources), daemon=True).start()
        win.after(15000, lambda: self._fv_slow_hint(token))

    def _fv_slow_hint(self, token):
        """搜索超过 15 秒时提示部分音源较慢，并允许重新搜索。"""
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists() or token != self._fv_search_token:
            return
        self._fv_search_btn.config(state=tk.NORMAL)
        if self._fv_pending:
            slow = "/".join(MUSICDL_SOURCE_CN.get(s, s) for s in self._fv_pending)
            self._fv_status_var.set(
                f"🔎 已收到 {len(self._fv_songs)} 首；{slow} 响应较慢，仍在等待 ...")

    def _fv_search_worker(self, token, keyword, sources):
        """每个音源一个线程并行搜索，谁先返回就先显示谁的结果。"""
        dl_dir = TEMP_DL_DIR
        os.makedirs(dl_dir, exist_ok=True)
        for src in sources:
            threading.Thread(target=self._fv_search_one_source,
                             args=(token, keyword, src, dl_dir), daemon=True).start()

    def _fv_search_one_source(self, token, keyword, src, dl_dir):
        """单个音源的搜索线程。"""
        try:
            client = MusicDlClient(
                music_sources=[src],
                init_music_clients_cfg={
                    src: {"work_dir": dl_dir, "max_retries": 1,
                          "search_size_per_source": 5}
                },
            )
            self._fv_clients[src] = client
            results = client.search(keyword=keyword) or {}
            songs = list(results.get(src) or [])
            self.root.after(0, lambda: self._fv_append_results(token, src, songs))
        except Exception as e:
            err = str(e)
            self.root.after(0, lambda: self._fv_append_results(token, src, [], err))

    def _fv_append_results(self, token, src, songs, err=None):
        """把某个音源的搜索结果追加到表格（其它音源较慢时也不会卡住界面）。"""
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists() or token != self._fv_search_token:
            return
        tree = self._fv_tree
        songs_sorted = sorted(
            songs or [],
            key=lambda x: self._fv_size_mb(self._fv_attr(x, "file_size", "")),
            reverse=True)
        for s in songs_sorted:
            name = str(self._fv_attr(s, "song_name", "") or "")
            singers = self._fv_attr(s, "singers", "")
            if isinstance(singers, (list, tuple)):
                artist = "、".join(str(x) for x in singers)
            else:
                artist = str(singers or "")
            album = str(self._fv_attr(s, "album", "") or "")
            ext = str(self._fv_attr(s, "ext", "") or "").lstrip(".").upper() or "未知"
            size = str(self._fv_attr(s, "file_size", "") or "")
            dur = str(self._fv_attr(s, "duration", "") or "")
            dur_sec = self._fv_dur_secs(dur)
            size_mb = self._fv_size_mb(size)
            if dur_sec > 60 and size_mb and (size_mb / dur_sec) < 0.01:
                size = f"{size} ⚠试听"
            raw_src = str(self._fv_attr(s, "source", "") or src)
            src_cn = MUSICDL_SOURCE_CN.get(raw_src, raw_src)
            iid = str(self._fv_row_seq)
            self._fv_row_seq += 1
            tree.insert("", tk.END, iid=iid,
                        values=("☐", name, artist, album, ext, size, dur, src_cn))
            self._fv_songs[iid] = s
            self._fv_pool.append((src, s))

        self._fv_pending.discard(src)
        if songs:
            self._fv_download_btn.config(state=tk.NORMAL)

        if not self._fv_pending:
            self._fv_progress.stop()
            self._fv_search_btn.config(state=tk.NORMAL)
            total = len(self._fv_songs)
            if total:
                self._fv_status_var.set(
                    f"✅ 搜索完成，共 {total} 首歌曲，勾选后点「下载选中内容」")
            else:
                hint = f"（{err}）" if err else ""
                self._fv_status_var.set(f"⚠️ 未搜索到结果{hint}，换个关键词或音源再试")
        else:
            self._fv_status_var.set(
                f"🔎 已收到 {len(self._fv_songs)} 首，仍在等待其他音源 ...")

    def _fv_on_click(self, event):
        """点击「选择」列切换勾选状态。"""
        tree = getattr(self, "_fv_tree", None)
        if tree is None:
            return
        if tree.identify_region(event.x, event.y) != "cell":
            return
        if tree.identify_column(event.x) != "#1":
            return
        iid = tree.identify_row(event.y)
        if not iid:
            return
        cur = tree.set(iid, "sel")
        tree.set(iid, "sel", "☐" if cur == "☑" else "☑")

    def _fv_on_double_click(self, event):
        """双击某一行直接下载该歌曲。"""
        tree = getattr(self, "_fv_tree", None)
        if tree is None:
            return
        iid = tree.identify_row(event.y)
        if not iid or iid not in self._fv_songs:
            return
        self._fv_start_download([(iid, self._fv_songs[iid])])

    def _fv_collect_songs(self):
        """按「下载范围」收集要下载的歌曲。"""
        tree = self._fv_tree
        all_rows = list(tree.get_children())
        checked = [iid for iid in all_rows if tree.set(iid, "sel") == "☑"]
        scope = self._fv_scope_var.get()
        if scope == "全选":
            chosen = all_rows
        elif scope == "未勾选":
            chosen = [iid for iid in all_rows if iid not in checked]
        else:
            chosen = checked
        return [(iid, self._fv_songs[iid]) for iid in chosen if iid in self._fv_songs]

    def _fv_download(self):
        """下载按钮入口。"""
        picked = self._fv_collect_songs()
        if not picked:
            win = getattr(self, "_fv_window", None)
            messagebox.showwarning("提示", "请先勾选要下载的歌曲（或调整下载范围）",
                                   parent=win if win is not None else None)
            return
        self._fv_start_download(picked)

    def _fv_start_download(self, picked):
        """确认后启动下载线程。"""
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists():
            return
        if not self._fv_clients:
            messagebox.showwarning("提示", "请先搜索歌曲再下载", parent=win)
            return
        preview_cnt = sum(
            1 for _iid, s in picked
            if (self._fv_dur_secs(self._fv_attr(s, "duration", "")) > 60
                and self._fv_size_mb(self._fv_attr(s, "file_size", ""))
                and self._fv_size_mb(self._fv_attr(s, "file_size", ""))
                / self._fv_dur_secs(self._fv_attr(s, "duration", "")) < 0.01))
        warn = (f"\n⚠ 其中 {preview_cnt} 首体积异常偏小，可能是试听片段，"
                "建议优先选 MP3/FLAC 且体积较大的结果。\n" if preview_cnt else "")
        if not messagebox.askyesno(
            "确认下载",
            f"确定下载选中的 {len(picked)} 首歌曲？\n\n"
            f"保存位置：download / 「歌名 - 歌手」目录{warn}",
            parent=win,
        ):
            return

        self._fv_search_btn.config(state=tk.DISABLED)
        self._fv_download_btn.config(state=tk.DISABLED)
        self._fv_progress.start(12)
        self._fv_status_var.set(f"⬇️ 正在下载 {len(picked)} 首歌曲，请稍候 ...")
        threading.Thread(target=self._fv_download_worker,
                         args=(picked,), daemon=True).start()

    @staticmethod
    def _fv_norm(text):
        """归一化歌名/歌手，用于跨音源匹配同名歌曲。"""
        return "".join(str(text or "").lower().split())

    def _fv_candidates(self, info):
        """为某首歌构建候选列表：用户所选结果优先，再补同名的其它音源结果。"""
        priority = {
            "KuwoMusicClient": 0, "MiguMusicClient": 1, "NeteaseMusicClient": 2,
            "QQMusicClient": 3, "KugouMusicClient": 4, "QianqianMusicClient": 5,
        }
        name = self._fv_norm(self._fv_attr(info, "song_name", ""))
        artist = self._fv_norm(self._fv_attr(info, "singers", ""))
        cands = [(str(self._fv_attr(info, "source", "") or ""), info)]
        for src, s in list(getattr(self, "_fv_pool", [])):
            if self._fv_norm(self._fv_attr(s, "song_name", "")) != name:
                continue
            other_artist = self._fv_norm(self._fv_attr(s, "singers", ""))
            if artist and other_artist and (artist not in other_artist
                                            and other_artist not in artist):
                continue
            cands.append((src, s))
        out, seen = [], set()
        for src, s in cands:
            key = (src, id(s))
            if key in seen:
                continue
            seen.add(key)
            out.append((src, s))
        out.sort(key=lambda x: priority.get(x[0], 9))
        return out

    def _fv_client_for(self, src, dl_dir):
        """按音源懒加载客户端（兜底下载其它音源时用）。"""
        client = self._fv_clients.get(src)
        if client is None:
            client = MusicDlClient(
                music_sources=[src],
                init_music_clients_cfg={
                    src: {"work_dir": dl_dir, "max_retries": 1,
                          "search_size_per_source": 5}
                },
            )
            self._fv_clients[src] = client
        return client

    def _fv_try_candidates(self, cands, info, dl_dir, errors):
        """依次尝试候选，返回 (完整版元组, 首个可用试听版元组)。"""
        declared = self._fv_dur_secs(self._fv_attr(info, "duration", ""))
        preview = None
        for src, cand in cands:
            try:
                client = self._fv_client_for(src, dl_dir)
                downloaded = client.download(song_infos=[cand]) or []
            except Exception as e:
                errors.append(f"{MUSICDL_SOURCE_CN.get(src, src)}：{e}")
                continue
            got = None
            for d in downloaded:
                save_path = (self._fv_attr(d, "save_path", "")
                             or self._fv_attr(d, "_save_path", ""))
                if save_path and os.path.exists(save_path):
                    got = (d, save_path)
                    break
            if got is None:
                continue
            d, save_path = got
            real = self._probe_duration(save_path)
            if real >= 60 and (declared <= 0 or real >= declared * 0.6):
                if preview is not None:
                    try:
                        os.remove(preview[1])
                    except Exception:
                        pass
                return (d, save_path, src, real), preview
            if preview is None:
                preview = (d, save_path, src, real)
            else:
                try:
                    os.remove(save_path)
                except Exception:
                    pass
        return None, preview

    def _fv_search_candidates(self, name, artist, dl_dir, skip_sources, errors):
        """池中没有完整版候选时，按关键词在较快的音源补搜同名结果。"""
        keyword = f"{name} {artist}".strip()
        out = []
        for src in ("KuwoMusicClient", "MiguMusicClient"):
            if src in skip_sources:
                continue
            try:
                client = self._fv_client_for(src, dl_dir)
                res = client.search(keyword=keyword) or {}
            except Exception as e:
                errors.append(f"{MUSICDL_SOURCE_CN.get(src, src)} 补搜失败：{e}")
                continue
            for s in (res.get(src) or []):
                if self._fv_norm(self._fv_attr(s, "song_name", "")) == self._fv_norm(name):
                    out.append((src, s))
            if out:
                break
        return out

    def _fv_download_worker(self, picked):
        """逐个下载并落到工程 download 目录，自动跳过试听片段，同时写入 SQLite 元数据。"""
        import shutil
        dl_dir = TEMP_DL_DIR
        os.makedirs(dl_dir, exist_ok=True)
        results = []
        errors = []
        for _iid, info in picked:
            declared = self._fv_dur_secs(self._fv_attr(info, "duration", ""))
            cands = self._fv_candidates(info)
            accepted, preview = self._fv_try_candidates(cands, info, dl_dir, errors)
            if accepted is None:
                extra = self._fv_search_candidates(
                    str(self._fv_attr(info, "song_name", "") or ""),
                    str(self._fv_attr(info, "singers", "") or ""),
                    dl_dir, {src for src, _ in cands}, errors)
                more_accepted, more_preview = self._fv_try_candidates(
                    extra, info, dl_dir, errors)
                accepted = more_accepted or accepted
                preview = preview or more_preview
            if accepted is None:
                accepted = preview
            if accepted is None:
                errors.append(f"《{self._fv_attr(info, 'song_name', '')}》未下载到可用文件")
                continue

            d, save_path, used_src, real_dur = accepted
            name = str(self._fv_attr(d, "song_name", "")
                       or self._fv_attr(info, "song_name", "") or "未知")
            singers = self._fv_attr(d, "singers", "") or self._fv_attr(info, "singers", "")
            if isinstance(singers, (list, tuple)):
                artist = "、".join(str(x) for x in singers)
            else:
                artist = str(singers or "")

            safe_name = _make_song_dir_name(name, artist)
            target_dir = os.path.join(APP_DIR, "download", safe_name)
            os.makedirs(target_dir, exist_ok=True)
            ext = os.path.splitext(save_path)[1].lower() or ".mp3"
            final_path = os.path.join(target_dir, f"{safe_name}{ext}")
            try:
                for old in os.listdir(target_dir):
                    if (old.lower().endswith((".mp3", ".flac", ".m4a", ".wav", ".ogg", ".aac"))
                            and old != os.path.basename(final_path)):
                        os.remove(os.path.join(target_dir, old))
                if os.path.exists(final_path):
                    os.remove(final_path)
                shutil.move(save_path, final_path)
            except Exception as e:
                errors.append(str(e))
                continue

            lrc_path = None
            old_lrc = os.path.splitext(save_path)[0] + ".lrc"
            if os.path.exists(old_lrc):
                lrc_path = os.path.join(target_dir, f"{safe_name}.lrc")
                try:
                    if os.path.exists(lrc_path):
                        os.remove(lrc_path)
                    shutil.move(old_lrc, lrc_path)
                except Exception as e:
                    print(f"移动歌词失败: {e}")
                    lrc_path = None

            duration = real_dur or self._probe_duration(final_path)
            is_preview = not (duration >= 60 and (declared <= 0 or duration >= declared * 0.6))
            try:
                _db_upsert_downloaded_song({"name": name, "artist": artist},
                                           safe_name, ext,
                                           duration=duration, source="musicdl")
            except Exception as e:
                print(f"写入元数据失败: {e}")

            results.append({
                "name": name, "artist": artist, "path": final_path,
                "dir": target_dir, "lrc": lrc_path, "duration": duration,
                "declared": declared,
                "source": MUSICDL_SOURCE_CN.get(used_src, used_src),
                "is_preview": is_preview,
            })

        self.root.after(0, lambda r=results, e=errors, n=len(picked):
                        self._fv_download_done(r, e, n))

    def _fv_download_done(self, results, errors, total):
        win = getattr(self, "_fv_window", None)
        if win is None or not win.winfo_exists():
            return
        self._fv_progress.stop()
        self._fv_search_btn.config(state=tk.NORMAL)
        self._fv_download_btn.config(state=tk.NORMAL)

        if not results:
            self._fv_status_var.set("❌ 下载失败，未获得可用文件")
            messagebox.showwarning(
                "下载失败",
                "未能下载到可用文件，请换个音源或结果再试。\n" +
                ("\n".join(errors[:3]) if errors else ""),
                parent=win)
            return

        preview_cnt = sum(1 for r in results if r.get("is_preview"))
        status = f"✅ 下载完成 {len(results)}/{total} 首，已保存到 download 目录"
        if preview_cnt:
            status += f"（其中 {preview_cnt} 首为试听片段）"
        self._fv_status_var.set(status)
        try:
            self._refresh_local_view_if_active()
        except Exception as e:
            print(f"刷新本地列表失败: {e}")

        names = "\n".join(
            f"• {r['name']} - {r['artist']}（{r.get('source', '')}，{r.get('duration', 0):.0f}s）"
            for r in results[:10])
        more = "" if len(results) <= 10 else f"\n… 共 {len(results)} 首"
        warn = ("\n⚠ 部分结果各音源均只提供试听片段，已按可用文件保存。"
                if preview_cnt else "")
        # 自动载入右侧试听面板，方便确认是否完整音频
        self._fv_preview_set_results(results)
        self._fv_status_var.set(
            f"{status}｜已在右侧载入「{results[0]['name']}」，点「▶ 播放」试听确认")
        print(f"下载完成：{len(results)} 首\n{names}{more}{warn}")

    def _fv_play_result(self, item):
        """下载完成后直接播放指定文件。"""
        song = {
            "name": item["name"],
            "artist": item["artist"],
            "source": "local",
            "mp3_path": item["path"],
            "dir_path": item["dir"],
            "lrc_path": item.get("lrc"),
            "duration": item.get("duration", 0),
        }
        self.stop_flag = True
        self._stop_progress_update()
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
        self._reset_progress()
        self.is_playing = False
        time_module.sleep(0.2)
        self._reset_progress()
        self.current_song = song
        # 避免播放结束后自动跳到列表里的下一首
        self.auto_play_index = len(self.songs)
        self.stop_flag = False
        threading.Thread(target=self._do_play_local, args=(song,), daemon=True).start()

        win = getattr(self, "_fv_window", None)
        if win is not None and win.winfo_exists():
            self._fv_preview_stop(quiet=True)
            try:
                self._fv_progress.stop()
            except Exception:
                pass
            win.destroy()
        self._fv_window = None

    def _download_full_selected(self):
        """下载列表里选中歌曲的完整版（尤其针对 [试听] 歌曲）。"""
        if not MUSICDL_AVAILABLE:
            messagebox.showinfo(
                "musicdl 未安装",
                "未检测到 musicdl，无法下载完整版。\n\n请在命令行执行：\n"
                "    pip install musicdl\n\n然后重启程序即可使用。")
            return
        selection = self.song_tree.selection()
        if not selection:
            messagebox.showwarning("提示", "请先在歌曲列表中选择一首歌曲")
            return
        index = int(self.song_tree.index(selection[0]))
        if not (0 <= index < len(self.songs)):
            return
        song = self.songs[index]
        if song.get("source") == "local":
            messagebox.showinfo("提示", "选中的是本地歌曲，本身已是完整音频，无需下载完整版")
            return
        song_name = song.get("name", "")
        artist = song.get("artist", "")
        is_preview = bool(song.get("is_preview"))
        hint = "该歌曲被标记为试听（通常只有 30 秒片段）" if is_preview else "该歌曲可正常播放"
        safe_name = _make_song_dir_name(song_name, artist)
        if not messagebox.askyesno(
            "下载完整版 (musicdl)",
            f"将用 musicdl 从多个音源搜索并下载完整版 MP3：\n\n"
            f"《{song_name} - {artist}》\n{hint}\n\n"
            f"保存目录：download / {safe_name}\n\n是否继续？"
        ):
            return
        save_dir = os.path.join(APP_DIR, "download", safe_name)
        self._download_full_with_musicdl_async(
            song, save_dir, safe_name,
            allow_switch_play=(self.current_song is song))

    def _play_selected_song(self):
        """右键菜单：播放选中的歌曲。"""
        selection = self.song_tree.selection()
        if selection:
            self._play_song(int(self.song_tree.index(selection[0])))

    def _on_song_right_click(self, event):
        """歌曲列表右键菜单。"""
        item = self.song_tree.identify_row(event.y)
        if not item:
            return
        self.song_tree.selection_set(item)
        self.song_tree.focus(item)
        try:
            index = int(self.song_tree.index(item))
            if 0 <= index < len(self.songs):
                song = self.songs[index]
                self.search_var.set(song.get("name", ""))
                self.delete_btn.config(
                    state=tk.NORMAL if song.get("source") == "local" else tk.DISABLED)
                hint = "  [试听，建议下载完整版]" if song.get("is_preview") else ""
                self.status_var.set(f"已选择: {song.get('name')} - {song.get('artist')}{hint}")
        except (ValueError, tk.TclError):
            pass
        try:
            self.song_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.song_context_menu.grab_release()
        return "break"

    def _do_play(self, song):
        song_name = f"{song['name']} - {song['artist']}"
        self.root.after(0, lambda: self.status_var.set(f"🎵 正在获取播放链接: {song_name}"))
        self.root.after(0, lambda: self.play_btn.config(state=tk.NORMAL))
        self.root.after(0, lambda: self.stop_btn.config(state=tk.NORMAL))
        self.root.after(0, lambda: self.search_var.set(song["name"]))
        
        expected_duration = song.get("duration", 0)
        current_song_name = song_name
        temp_file = os.path.join(TEMP_DIR, "temp_music.mp3")
        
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
        
        # 如果是试听版本，标记但不自动下载补全（用户可手动在“下载MP3”中使用 musicdl 下载）
        if is_preview:
            song["is_preview"] = True
            self.root.after(0, lambda: self._update_song_display())
            self.root.after(0, lambda: self.status_var.set("⚠️ 检测到试听版（30s），如需完整版请点击“下载MP3”使用 musicdl 下载"))
        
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
        """Ctrl+F10: 停止播放并隐藏界面（完全隐藏，不显示任何图标）"""
        try:
            self._stop()
        except Exception as e:
            print(f"隐藏前停止播放失败: {e}")
        try:
            self.root.withdraw()
        except Exception as e:
            print(f"隐藏主界面失败: {e}")
        # 隐藏浮动窗口（保留实例，F12 可再次显示）
        if self.floating_lyric_window:
            try:
                if self.floating_lyric_window.winfo_exists():
                    self.floating_lyric_window.withdraw()
            except Exception:
                pass
        return "break"
    
    def _on_f11(self, event=None):
        """Ctrl+F11: 显示界面"""
        try:
            self.root.deiconify()
            self.root.state("normal")  # 兼容被最小化而不是 withdraw 的情况
            self.root.lift()
            # 临时置顶确保从其他窗口后面恢复，随后取消置顶
            self.root.attributes("-topmost", True)
            self.root.after(250, lambda: self._safe_set_topmost(False))
            self.root.focus_force()
        except Exception as e:
            print(f"恢复主界面失败: {e}")
        # 主界面显示后，隐藏浮动窗口
        if self.floating_lyric_window:
            try:
                self.floating_lyric_window.withdraw()
            except Exception:
                pass
        if hasattr(self, "status_var"):
            self.status_var.set("已恢复主界面")
        return "break"

    def _safe_set_topmost(self, value):
        try:
            self.root.attributes("-topmost", value)
        except Exception:
            pass
    
    def _on_f12(self, event=None):
        """Ctrl+F12: 隐藏界面，只显示浮动歌词栏"""
        try:
            self.root.withdraw()
        except Exception as e:
            print(f"隐藏主界面失败: {e}")

        # 浮动窗口可能已被双击关闭，先校验可用性
        if self.floating_lyric_window:
            try:
                alive = self.floating_lyric_window.winfo_exists()
            except Exception:
                alive = False
            if not alive:
                self.floating_lyric_window = None
                self.floating_lyric_label = None
                self._floating_update_id = None

        if self.floating_lyric_window:
            try:
                self.floating_lyric_window.deiconify()
                self.floating_lyric_window.attributes("-topmost", True)
                # 更新到保存的位置
                if self.floating_lyric_pos and "x" in self.floating_lyric_pos and "y" in self.floating_lyric_pos:
                    screen_width = self.floating_lyric_window.winfo_screenwidth()
                    screen_height = self.floating_lyric_window.winfo_screenheight()
                    self.floating_lyric_window.update_idletasks()
                    width = self.floating_lyric_window.winfo_width()
                    height = self.floating_lyric_window.winfo_height()
                    x = max(0, min(self.floating_lyric_pos["x"], screen_width - width))
                    y = max(0, min(self.floating_lyric_pos["y"], screen_height - height))
                    self.floating_lyric_window.geometry(f"+{x}+{y}")
                self._render_floating_lyric()
                self._schedule_floating_update()
            except Exception as e:
                print(f"恢复浮动歌词失败: {e}")
        else:
            # 如果浮动窗口不存在，创建它
            self._show_floating_lyric()
        return "break"

    def _schedule_floating_update(self):
        """只保留一个浮动歌词刷新定时器，避免多次 F12 后重复叠加。"""
        if not self.floating_lyric_window:
            return
        if self._floating_update_id:
            try:
                self.floating_lyric_window.after_cancel(self._floating_update_id)
            except Exception:
                pass
        try:
            self._floating_update_id = self.floating_lyric_window.after(
                500, self._update_floating_lyric)
        except Exception:
            self._floating_update_id = None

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
        
        # 更新歌词内容并安排定时刷新
        self._render_floating_lyric()
        self._schedule_floating_update()

    def _render_floating_lyric(self):
        """只渲染当前歌词，不负责定时器。"""
        if not self.floating_lyric_window or not self.floating_lyric_label:
            return
        try:
            if not self.floating_lyric_window.winfo_exists():
                self.floating_lyric_window = None
                self.floating_lyric_label = None
                self._floating_update_id = None
                return
            if self.current_lyrics:
                current_time = self._get_current_time()
                current_lyric_text = self._get_current_lyric_text(current_time)
                if current_lyric_text:
                    self.floating_lyric_label.config(text=current_lyric_text)
                elif self.current_song:
                    self.floating_lyric_label.config(
                        text=f"{self.current_song['name']} - {self.current_song['artist']}")
            elif self.current_song:
                self.floating_lyric_label.config(
                    text=f"{self.current_song['name']} - {self.current_song['artist']}")
        except Exception as e:
            print(f"更新浮动歌词失败: {e}")

    def _update_floating_lyric(self):
        """定时器回调：渲染一次并安排下一次。"""
        self._floating_update_id = None
        self._render_floating_lyric()
        self._schedule_floating_update()
    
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
            if self._floating_update_id:
                try:
                    self.floating_lyric_window.after_cancel(self._floating_update_id)
                except Exception:
                    pass
            self.floating_lyric_window.destroy()
            self.floating_lyric_window = None
            self.floating_lyric_label = None
            self._floating_update_id = None
        self._on_f11()
    
    def _download_current_song(self):
        """下载当前播放的歌曲到以歌曲名命名的子目录"""
        if not self.current_song:
            messagebox.showwarning("提示", "没有正在播放的歌曲")
            return
        
        song = self.current_song
        download_root = os.path.join(APP_DIR, "download")
        os.makedirs(download_root, exist_ok=True)
        
        safe_name = _make_song_dir_name(song.get("name"), song.get("artist"))

        song_dir = os.path.join(download_root, safe_name)
        os.makedirs(song_dir, exist_ok=True)
        
        # 使用当前播放的临时文件路径
        temp_file = self.current_temp_file or os.path.join(TEMP_DIR, "temp_music.mp3")

        # 如果当前播放的是试听版，优先尝试用 musicdl 下载完整版
        if song.get("is_preview") and MUSICDL_AVAILABLE:
            confirm = messagebox.askyesno(
                "检测到试听版",
                f"当前歌曲《{song['name']} - {song['artist']}》检测到为试听版（30秒）。\n\n"
                f"是否使用 musicdl 下载完整版？\n"
                f"（下载完成后会提示，不会自动切换当前播放）"
            )
            if confirm:
                self._download_full_with_musicdl_async(song, song_dir, safe_name,
                                                      allow_switch_play=True)
                return
        
        # 根据临时文件的扩展名决定保存的文件类型
        file_ext = os.path.splitext(temp_file)[1].lower()
        if file_ext == '.wav':
            audio_path = os.path.join(song_dir, f"{safe_name}.wav")
        else:  # mp3
            audio_path = os.path.join(song_dir, f"{safe_name}.mp3")
        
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
        
        try:
            _db_upsert_downloaded_song(song, safe_name, file_ext, source="local")
        except Exception as e:
            messagebox.showerror("错误", f"保存元数据到SQLite失败: {e}")
            self.status_var.set("下载失败")
            return
        
        self._refresh_local_view_if_active()
        self.status_var.set(f"已下载: {safe_name}")
        messagebox.showinfo("成功", f"已下载到:\n{song_dir}")
    
    def _refresh_local_view_if_active(self):
        """下载完成后，若当前正显示本地歌曲，则按统一规则重新加载并排序。"""
        if getattr(self, "result_title_var", None) and self.result_title_var.get() == "本地歌曲":
            self._load_local_songs(getattr(self, "current_page", 0))

    def _update_sort_control(self):
        """同步排序按钮文字与下拉菜单的选中状态。"""
        if not hasattr(self, "sort_btn"):
            return
        key = getattr(self, "local_sort_key", "name")
        arrow = "↓" if getattr(self, "local_sort_reverse", False) else "↑"
        self.sort_btn.config(text=f"🔀 排序: {LOCAL_SORT_SHORT_LABELS.get(key, '歌名')}{arrow}")
        if hasattr(self, "local_sort_var"):
            self.local_sort_var.set(key)
        if hasattr(self, "local_sort_reverse_var"):
            self.local_sort_reverse_var.set(getattr(self, "local_sort_reverse", False))

    def _show_sort_menu(self):
        """弹出本地歌曲排序菜单。"""
        if not hasattr(self, "sort_menu"):
            return
        self._update_sort_control()
        try:
            x = self.sort_btn.winfo_rootx()
            y = self.sort_btn.winfo_rooty() + self.sort_btn.winfo_height()
            self.sort_menu.tk_popup(x, y)
        finally:
            try:
                self.sort_menu.grab_release()
            except tk.TclError:
                pass

    def _toggle_local_sort_order(self):
        """下拉菜单里切换升序/降序。"""
        self.local_sort_reverse = bool(self.local_sort_reverse_var.get())
        self._apply_local_sort()

    def _song_mtime(self, song):
        """取歌曲文件（或目录）的修改时间，用于“按时间”排序。"""
        if "_mtime" in song:
            return song["_mtime"]
        value = 0
        for path in (song.get("mp3_path"), song.get("dir_path")):
            if path and os.path.exists(path):
                try:
                    value = os.path.getmtime(path)
                    break
                except Exception:
                    pass
        song["_mtime"] = value
        return value

    @staticmethod
    def _song_size(song_or_path):
        """取音频文件大小（字节），用于“按文件大小”排序；优先用已缓存的 size。"""
        if isinstance(song_or_path, dict):
            cached = song_or_path.get("size")
            if cached is not None:
                return int(cached)
            path = song_or_path.get("mp3_path")
        else:
            path = song_or_path
        try:
            return os.path.getsize(path) if path and os.path.exists(path) else 0
        except (OSError, TypeError, ValueError):
            return 0

    def _sort_local_songs_list(self, songs):
        """按当前选择的字段排序本地歌曲列表（歌名作次级排序键保证稳定）。"""
        key = getattr(self, "local_sort_key", "name")
        reverse = getattr(self, "local_sort_reverse", False)

        if key == "name":
            songs.sort(key=lambda s: _song_sort_key(s.get("artist") or ""))
            songs.sort(key=lambda s: _song_sort_key(s.get("name") or ""), reverse=reverse)
            return
        if key == "artist":
            songs.sort(key=lambda s: _song_sort_key(s.get("name") or ""))
            songs.sort(key=lambda s: _song_sort_key(s.get("artist") or ""), reverse=reverse)
            return

        # 其余字段：先按歌名排好作为次级顺序，再按主字段稳定排序
        songs.sort(key=lambda s: _song_sort_key(s.get("name") or ""))
        if key == "duration":
            main = lambda s: int(s.get("duration") or 0)
        elif key == "mtime":
            main = lambda s: self._song_mtime(s)
        elif key == "size":
            main = lambda s: self._song_size(s)
        elif key == "ext":
            main = lambda s: (s.get("ext") or "").lower()
        elif key == "lyric":
            main = lambda s: 1 if s.get("has_lrc") else 0
        elif key == "source":
            main = lambda s: (s.get("db_source") or "").lower()
        elif key == "added":
            main = lambda s: s.get("added") or ""
        else:
            return
        songs.sort(key=main, reverse=reverse)

    def _apply_local_sort(self):
        """对已加载的本地歌曲重新排序并回到第一页。"""
        if not hasattr(self, "all_local_songs") or not self.all_local_songs:
            return
        self._sort_local_songs_list(self.all_local_songs)
        self.current_page = 0
        self._show_local_page(0)
        self._update_sort_control()
        label = LOCAL_SORT_SHORT_LABELS.get(getattr(self, "local_sort_key", "name"), "歌名")
        order = "降序" if getattr(self, "local_sort_reverse", False) else "升序"
        self.status_var.set(f"已按{label}{order}排列，共 {len(self.all_local_songs)} 首本地歌曲")

    def _sort_local_songs(self, key):
        """在排序菜单中切换排序字段。"""
        if key not in LOCAL_SORT_DEFAULTS:
            return
        if key != getattr(self, "local_sort_key", None):
            self.local_sort_key = key
            self.local_sort_reverse = LOCAL_SORT_DEFAULTS[key]
        self._update_sort_control()

        # 若当前不是本地歌曲列表，先加载再应用新排序
        if (self.result_title_var.get() != "本地歌曲"
                or not getattr(self, "all_local_songs", None)):
            self._load_local_songs(0)
            return
        self._apply_local_sort()

    def _load_local_songs(self, page=0):
        """加载本地已下载的歌曲列表"""
        download_root = os.path.join(APP_DIR, "download")
        if not os.path.exists(download_root):
            self._show_custom_dialog("提示", "暂无本地歌曲，请先下载歌曲", "info")
            return

        # 把旧版遗留目录补录进 SQLite，然后只从数据库读取元数据
        _db_sync_from_disk()
        local_songs = []
        for meta in _db_get_songs():
            dir_name = meta.get("dir_name")
            if not dir_name:
                continue
            dir_path = os.path.join(download_root, dir_name)
            if not os.path.isdir(dir_path):
                continue

            try:
                name = meta.get("song_name") or dir_name
                artist = meta.get("artist") or "未知"
                duration = meta.get("duration") or 0
                if duration:
                    duration_sec = int(duration // 1000 if duration > 1000 else duration)
                else:
                    duration_sec = 0
                mins = duration_sec // 60
                secs = duration_sec % 60
                duration_text = f" ({mins}:{secs:02d})" if mins > 0 else ""
                
                display_text = f"[本地] {name} - {artist}{duration_text}"
                
                # 支持 MP3 / WAV / FLAC 等格式（无损文件直接播放，不转码）
                audio_path = None
                if meta.get("local_mp3"):
                    audio_path = os.path.join(dir_path, meta["local_mp3"])
                elif meta.get("local_wav"):
                    audio_path = os.path.join(dir_path, meta["local_wav"])
                else:
                    # 尝试查找目录中的音频文件
                    for f in os.listdir(dir_path):
                        if f.lower().endswith(AUDIO_EXTS):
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
                
                lrc_name = meta.get("lrc_path") or f"{dir_name}.lrc"
                lrc_path = os.path.join(dir_path, lrc_name)
                if not os.path.exists(lrc_path):
                    lrc_path = None

                local_songs.append({
                    "name": name,
                    "artist": artist,
                    "id": meta.get("song_id"),
                    "display": display_text,
                    "is_preview": False,
                    "duration": duration_sec,
                    "source": "local",
                    "dir_name": dir_name,
                    "dir_path": dir_path,
                    "mp3_path": audio_path,  # 统一使用 mp3_path 字段，可以是 .mp3 或 .wav
                    "lrc_path": lrc_path,
                    # 新增排序维度所需字段
                    "size": self._song_size(audio_path),
                    "ext": os.path.splitext(audio_path)[1].lower(),
                    "has_lrc": bool(lrc_path),
                    "db_source": (meta.get("source") or "").lower(),
                    "added": meta.get("downloaded_at") or "",
                })
            except Exception as e:
                print(f"读取 {dir_name} 元数据失败: {e}")
                continue
        
        if not local_songs:
            self._show_custom_dialog("提示", "暂无本地歌曲，请先下载歌曲", "info")
            return
        
        # 按当前选中的排序字段排列（默认按歌名拼音升序）
        self._sort_local_songs_list(local_songs)
        self._update_sort_control()
        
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
        
        self._configure_song_tree_tags()
        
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
                
                _db_upsert_song(
                    name, artist, file_name, duration=duration_sec,
                    local_mp3=f"{file_name}{file_ext}" if audio_key == "local_mp3" else None,
                    local_wav=f"{file_name}{file_ext}" if audio_key == "local_wav" else None,
                    song_id=None, source="local"
                )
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
            
            # 更新 SQLite 中的歌词路径
            _db_update_lrc(self.current_song.get("dir_name"), lrc_filename)
            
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
            self.lyric_tree.tag_configure("playing", foreground=color, font=("Microsoft YaHei", 15, "bold"))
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
            
            # 更新 SQLite：清空歌词路径
            _db_update_lrc(self.current_song.get("dir_name"), None)
            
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
        """显示关于对话框：内容可滚动、底部按钮常驻、窗口可移动/调整大小。"""
        dialog = tk.Toplevel(self.root)
        dialog.title("关于 - MP3 音乐播放器")
        dialog.transient(self.root)
        dialog.resizable(True, True)          # 允许拖动窗口、调整大小
        dialog.minsize(460, 360)             # 缩小到下限仍保留操作区

        # 背景色跟随当前主题
        theme = getattr(self, "current_theme", "light")
        if theme == "dark":
            bg, fg_head, fg_body = "#2d2d2d", "#90caf9", "#e0e0e0"
        elif theme == "qqmusic":
            bg, fg_head, fg_body = "#0a0a0a", "#00bfff", "#d0d0d0"
        else:
            bg, fg_head, fg_body = "#ffffff", "#1976D2", "#555555"
        dialog.configure(bg=bg)

        def _close_dialog():
            dialog.unbind_all("<MouseWheel>")
            dialog.destroy()

        # 底部按钮区：固定不动，任何尺寸下都能看到并点击
        bottom = tk.Frame(dialog, bg=bg)
        bottom.pack(side=tk.BOTTOM, fill=tk.X, pady=(6, 12))
        ttk.Button(bottom, text="确定", command=_close_dialog, width=15).pack()
        ttk.Label(bottom, text="提示：可用鼠标滚轮上下浏览，窗口可拖动/拉大",
                  font=("Microsoft YaHei", 8), foreground="#888").pack(pady=(6, 0))

        # 可滚动内容区（Canvas + Scrollbar + 内部 Frame）
        container = tk.Frame(dialog, bg=bg)
        container.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(container, bg=bg, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(container, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        content = tk.Frame(canvas, bg=bg)
        win_id = canvas.create_window((0, 0), window=content, anchor="nw")

        def _refresh_scrollregion():
            # 滚动区域宽度取「内容宽度」与「可视宽度」的较大值，避免右侧文字被裁
            try:
                bbox = canvas.bbox("all")
                if bbox:
                    w = max(bbox[2], canvas.winfo_width(), 420)
                    canvas.configure(scrollregion=(0, 0, w, bbox[3]))
            except tk.TclError:
                pass

        def _on_content_configure(_event=None):
            _refresh_scrollregion()

        def _on_canvas_configure(event):
            try:
                canvas.itemconfig(win_id, width=max(event.width, 420))
            except tk.TclError:
                pass
            _refresh_scrollregion()

        content.bind("<Configure>", _on_content_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _on_mousewheel(event):
            # Windows: event.delta 为 120 的倍数；方向取反使向下滚=内容下移
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            return "break"

        # 绑定到整个对话框，鼠标在任意子控件上滚动都生效
        dialog.bind_all("<MouseWheel>", _on_mousewheel)
        dialog.protocol("WM_DELETE_WINDOW", _close_dialog)

        # ---- 内容 ----
        tk.Label(content, text="🎵 MP3 音乐播放器",
                 font=("Microsoft YaHei", 16, "bold"), fg=fg_head, bg=bg).pack(pady=(16, 4))
        tk.Label(content, text=f"版本 {APP_VERSION}  制作：丁丁",
                 font=("Microsoft YaHei", 9), fg=fg_body, bg=bg).pack()

        ttk.Separator(content, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=24, pady=10)

        tk.Label(content, text="📋 程序功能", font=("Microsoft YaHei", 10, "bold"),
                 fg=fg_head, bg=bg).pack(anchor="w", padx=24)
        for feat in ["• 搜索和播放网络音乐（多源自动切换）", "• 下载 MP3 音乐到本地",
                     "• 试听歌曲一键下载完整版（musicdl 多源补全）",
                     "• 导入/管理本地歌曲（9 种排序：歌名/歌手/时长/时间/大小/格式/歌词/来源/入库）",
                     "• 最新流行/试听歌曲快速识别与标记", "• 自动搜索歌词（LRC）",
                     "• 桌面悬浮歌词显示（支持拖拽）", "• 三种主题、自定义歌词字体颜色",
                     "• 歌曲列表右键菜单：播放 / 下载完整版",
                     "• SQLite 元数据管理，安全补录不删文件"]:
            tk.Label(content, text=feat, font=("Microsoft YaHei", 9), fg=fg_body, bg=bg,
                     justify=tk.LEFT).pack(anchor="w", padx=32)

        tk.Label(content, text="⌨ 快捷键 / 操作", font=("Microsoft YaHei", 10, "bold"),
                 fg=fg_head, bg=bg).pack(anchor="w", padx=24, pady=(14, 0))
        for sc in ["• 搜索框 Enter：搜索歌曲", "• 双击歌曲：播放",
                   "• 右键歌曲：播放 / 下载完整版 (musicdl)",
                   "• 「🎵 完整版」按钮：为试听歌曲下载完整 MP3",
                   "• 进度条点击/拖拽：跳转位置", "• 悬浮歌词双击：显示主界面",
                   "",
                   "  全局热键（即使窗口隐藏也能响应）:",
                   "• Ctrl+F7：播放上一首",
                   "• Ctrl+F8：播放下一首",
                   "• Ctrl+F10：停止播放并隐藏界面",
                   "• Ctrl+F11：显示主界面",
                   "• Ctrl+F12：隐藏界面仅显示浮动歌词"]:
            tk.Label(content, text=sc, font=("Microsoft YaHei", 9), fg=fg_body, bg=bg,
                     justify=tk.LEFT).pack(anchor="w", padx=32)

        # ---- 初始尺寸：按内容自适应，且不超过屏幕可用高度，居中并限制在屏幕内 ----
        dialog.update_idletasks()
        req_h = content.winfo_reqheight() + 90   # 内容 + 标题栏/按钮区余量
        screen_w = dialog.winfo_screenwidth()
        screen_h = dialog.winfo_screenheight()
        win_w = 500
        win_h = min(max(req_h, 420), max(int(screen_h * 0.85), 420))
        x = max(0, (screen_w - win_w) // 2)
        y = max(0, (screen_h - win_h) // 2)
        dialog.geometry(f"{win_w}x{win_h}+{x}+{y}")
        dialog.update_idletasks()
        _refresh_scrollregion()

        dialog.grab_set()
        # 初始把滚动条置顶
        canvas.yview_moveto(0)
        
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
            f"确定要删除以下歌曲吗？\n\n{song_name}\n\n将删除该目录下的MP3、LRC文件和数据库中的元数据，此操作不可恢复！",
        )
        
        if not confirm:
            return
        
        try:
            import shutil
            shutil.rmtree(dir_path)
            _db_delete_song(song.get("dir_name"))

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
        """清理临时文件：播放缓存、搜索/下载中间文件，仅保留 download 里正式下载的歌曲。"""
        import shutil
        # 播放缓存 temp_music*.mp3
        try:
            for filename in os.listdir(TEMP_DIR):
                if filename.startswith("temp_music") and filename.endswith(".mp3"):
                    try:
                        os.remove(os.path.join(TEMP_DIR, filename))
                    except Exception:
                        pass
        except Exception:
            pass
        # 下载中间目录（musicdl 搜索/下载过程产生的文件）
        for dl_dir in (TEMP_DL_DIR,) + LEGACY_TEMP_DL_DIRS:
            if os.path.isdir(dl_dir):
                try:
                    shutil.rmtree(dl_dir, ignore_errors=True)
                except Exception as e:
                    print(f"清理临时下载目录失败 {dl_dir}: {e}")
                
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
    root.title(f"音乐播放器 v{APP_VERSION}")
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