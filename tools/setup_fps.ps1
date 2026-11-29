# GameMaster: разовая настройка счётчика FPS (запускать через setup_fps.cmd — он сам попросит права администратора).
# Добавляет твою учётку в группу «Пользователи журналов производительности» (S-1-5-32-559) — так же делает
# Xbox Game Bar для своего счётчика FPS. После этого GameMaster может видеть, сколько кадров рисует игра.
# Нужна перезагрузка (или выйти из учётки и зайти снова). Повторный запуск безопасен.
# Отменить (в админской PowerShell): Remove-LocalGroupMember -SID S-1-5-32-559 -Member <SID>
param([Parameter(Mandatory = $true)][string]$UserSid)
try {
    if ($UserSid -notmatch '^S-1-5-21-[0-9-]+$') { throw "Странный SID: $UserSid" }
    $already = @(Get-LocalGroupMember -SID S-1-5-32-559 -ErrorAction SilentlyContinue | Where-Object { $_.SID.Value -eq $UserSid }).Count -gt 0
    if (-not $already) { Add-LocalGroupMember -SID S-1-5-32-559 -Member $UserSid -ErrorAction Stop }
    Write-Host ''
    Write-Host 'Готово! Перезагрузи ПК — после этого кнопка «FPS» в GameMaster заработает.' -ForegroundColor Green
} catch {
    Write-Host ''
    Write-Host "Не получилось: $($_.Exception.Message)" -ForegroundColor Red
}
Write-Host ''
Read-Host 'Нажми Enter, чтобы закрыть'