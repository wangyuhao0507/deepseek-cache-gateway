@echo off
chcp 65001 >nul
title DeepSeek Cache Gateway Monitor

cd /d d:\AI\cache_optimizer

echo.
echo ========================================
echo   DeepSeek Cache Gateway v0.3.0
echo ========================================
echo.

python -m deepseek_gateway.launch

pause