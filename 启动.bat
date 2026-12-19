@echo off
chcp 936 >nul
cd /d "%~dp0"
title 小百软件管家
echo ============================================
echo   小百软件管家  正在启动...
echo ============================================
echo.
python "小百软件管家.py" %*
if errorlevel 1 (
  echo.
  echo [启动失败] 未找到 Python 3，或程序异常退出。
  echo 请确认已安装 Python 3 并加入 PATH；或联系作者获取独立 exe 版本。
  echo.
  pause
)
