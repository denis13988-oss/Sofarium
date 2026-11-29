@echo off
rem GameMaster: разовая настройка счётчика FPS. Windows спросит права администратора — нажми «Да».
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; Start-Process powershell -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File \"%~dp0setup_fps.ps1\" -UserSid ' + $sid)"
