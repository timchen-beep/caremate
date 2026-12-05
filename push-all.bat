@REM 作用：一次推送 main 与 web/qt 两条迭代分支（本地辅助脚本）
@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在推送 main 与 web/qt 两条迭代分支（首次会弹出 GitHub 登录，请允许）...
git push origin main web qt
echo.
echo 推送结束。按任意键关闭。
pause >nul

