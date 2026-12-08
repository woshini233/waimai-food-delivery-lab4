@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动「外卖点餐与配送系统」...
echo 演示账号：顾客 13600000001 / 商家 13800000001 / 骑手 13700000001 / 管理员 13900000000
echo 统一密码：Passw0rd
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m waimai
) else (
    python -m waimai
)
if errorlevel 1 pause
