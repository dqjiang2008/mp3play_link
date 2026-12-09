"""安全版迁移脚本：把 download 目录下尚未入库的旧歌曲补录到 SQLite。

不会删除任何文件；程序启动时也会自动执行同样的补录。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from testmp3 import DB_FILE, _db_get_songs, _db_sync_from_disk


if __name__ == "__main__":
    added = _db_sync_from_disk()
    print(f"本次补录 {added} 条记录")
    print(f"数据库现有 {len(_db_get_songs())} 条记录：{DB_FILE}")
