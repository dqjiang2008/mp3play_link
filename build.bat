@echo off
chcp 65001 >nul
echo ========================================
echo   音乐播放器 v1.1.0 - 发行打包工具
echo ========================================
echo.

echo [1/3] 检查 PyInstaller...
pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo 正在安装 PyInstaller...
    pip install pyinstaller
) else (
    echo PyInstaller 已安装
)
echo.

echo [2/3] 开始打包（约1-3分钟，请耐心等待）...
pyinstaller --clean music_player.spec

echo.
echo [3/3] 创建发布目录...

if exist "dist\音乐播放器.exe" (
    if exist "发布版本" rmdir /s /q "发布版本"
    mkdir "发布版本"
    copy "dist\音乐播放器.exe" "发布版本\" >nul
    copy "config.json" "发布版本\" >nul
    copy "music_player.ico" "发布版本\" >nul
    copy "说明.txt" "发布版本\" >nul
    copy "README.md" "发布版本\" >nul
    echo.
    echo ========================================
    echo   打包完成！
    echo ========================================
    echo.
    for %%A in ("发布版本\音乐播放器.exe") do echo 文件大小: %%~zA 字节
    echo.
    echo 发布文件:
    echo   - 音乐播放器.exe  (主程序)
    echo   - config.json     (配置)
    echo   - music_player.ico(图标)
    echo   - 说明.txt        (使用说明)
    echo   - README.md       (详细文档)
    echo.
    echo 使用说明:
    echo 1. 将"发布版本"整个文件夹复制给用户
    echo 2. 用户双击"音乐播放器.exe"即可运行
    echo 3. 下载的歌曲会自动保存在"download"文件夹
    echo 4. 数据库为空模板，程序启动后自动从磁盘补录歌曲
    echo.
) else (
    echo.
    echo 打包失败！请检查上方错误信息。
    echo.
)

pause
