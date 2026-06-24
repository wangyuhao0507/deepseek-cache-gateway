@echo off
chcp 65001 >nul
title DeepSeek Cache Gateway Monitor

cd /d "%~dp0"

echo.
echo ========================================
echo   DeepSeek Cache Gateway v0.3.0
echo ========================================
echo.
echo   📄 配置文件: config.yaml
echo   🖥  监控面板: http://localhost:8080
echo.
echo   按 Ctrl+C 停止所有服务
echo ========================================
echo.

python -m deepseek_gateway.launch

pause
