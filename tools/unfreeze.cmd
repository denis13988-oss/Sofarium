@echo off
rem Emergency: resume every program GameMaster paused for a game ("Vse dlya igry" mode).
cd /d "%~dp0.."
if exist "runtime\python.exe" (set PY=runtime\python.exe) else (set PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe)
"%PY%" -m modules.game_focus
pause
