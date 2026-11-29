@echo off
rem GameMaster: разовая настройка лимита Xbox на время фильма. Windows спросит права администратора — нажми «Да».
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; Start-Process powershell -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File \"%~dp0setup_xbox_limit.ps1\" -UserSid ' + $sid)"
