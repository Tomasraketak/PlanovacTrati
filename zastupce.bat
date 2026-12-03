@echo off
REM Vytvori ikonu a zastupce "Planovac trati" na plose (dvojklik aktualizuje a spusti program)
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0zastupce.ps1"
pause
