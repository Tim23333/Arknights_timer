@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -m tools.game_update.update %*
if errorlevel 1 (
  echo 更新失败。请查看上方来源核对或提取错误，正式数据以最终校验结果为准。
) else (
  echo 更新完成，请重启主程序加载 game_data。
)
pause
