# GameMaster: разовая настройка автоприоритета фильма для Xbox (версия 2).
# Запускать через setup_xbox_limit.cmd (он сам попросит права администратора). Повторный запуск безопасен.
#
# Зачем: игры Xbox качает служба Gaming Services (gamingservicesnet.exe) мимо «Оптимизации доставки»,
# и её скорость обычной программе не ограничить. Поэтому:
#  1. Кладёт скрипт в C:\Program Files\GameMaster\xbox_limit.ps1 (туда без админа писать нельзя —
#     подменить его никто не сможет).
#  2. Создаёт задачу планировщика «GameMaster XboxLimit» (от SYSTEM). Она читает команду из
#     xbox_limit.txt в папке GameMaster:
#       off        — всё как обычно;
#       suspend    — загрузчики Xbox (gamingservicesnet + gamingservices) и EA (EABackgroundService)
#                    на «стоп-кадр», пока фильм набирает запас;
#       duty N     — притормозить: N% времени на паузе (N = 10…90);
#       qos K      — сетевое ограничение Windows QoS для загрузчика Xbox (K Кбит/с, проверка способа);
#       dl M       — лимит «Оптимизации доставки» M Мбит/с (на игры Xbox не действует, оставлен для обновлений).
#     Пауза держится, только пока GameMaster каждые несколько секунд подтверждает команду: если сервер
#     упал или ПК уснул — через 20 с загрузчик отпускается сам (и в любом случае не дольше 15 минут подряд).
#  3. Разрешает твоей учётке запускать эту задачу — так GameMaster включает это без окна UAC.
# Удалить: Unregister-ScheduledTask -TaskName 'GameMaster XboxLimit'; Remove-Item 'C:\Program Files\GameMaster' -Recurse
param([Parameter(Mandatory = $true)][string]$UserSid)
$ErrorActionPreference = 'Stop'
try {
    if ($UserSid -notmatch '^S-1-5-21-[0-9-]+$') { throw "Странный SID: $UserSid" }
    $root = Split-Path -Parent $PSScriptRoot
    $valueFile = Join-Path $root 'xbox_limit.txt'
    $stateFile = Join-Path $root 'xbox_limit_state.txt'
    $dir = Join-Path $env:ProgramFiles 'GameMaster'
    New-Item -ItemType Directory -Force -Path $dir | Out-Null

    $body = @'
$vf = '__VALUE__'
$sf = '__STATE__'
$targets = @('gamingservicesnet', 'gamingservices', 'EABackgroundService')
function Log($m) { try { "$(Get-Date -Format s) $m" | Set-Content -Path $sf -Encoding UTF8 } catch {} }
function Cmd {
    $c = 'off'
    try { $c = ([IO.File]::ReadAllText($vf)).Trim().ToLower() } catch {}
    if ($c -match '^\d+$') { $c = "dl $c" }
    if ($c -notmatch '^(off|suspend|duty [1-9]0|qos \d{2,7}|dl \d{1,4})$') { $c = 'off' }
    return $c
}
function Fresh { try { ((Get-Date) - (Get-Item $vf).LastWriteTime).TotalSeconds -lt 20 } catch { $false } }
Add-Type -Name N -Namespace GM -MemberDefinition @"
[DllImport("ntdll.dll")] public static extern int NtSuspendProcess(IntPtr h);
[DllImport("ntdll.dll")] public static extern int NtResumeProcess(IntPtr h);
"@
$script:susp = $false
$script:err = ''
function Suspend-Dl {
    if ($script:susp) { return }
    foreach ($p in Get-Process -Name $targets -ErrorAction SilentlyContinue) {
        try { $r = [GM.N]::NtSuspendProcess($p.Handle); if ($r -ne 0) { $script:err = "suspend 0x{0:X}" -f $r } } catch { $script:err = $_.Exception.Message }
    }
    $script:susp = $true
}
function Resume-Dl {
    foreach ($p in Get-Process -Name $targets -ErrorAction SilentlyContinue) {
        for ($i = 0; $i -lt 3; $i++) { try { [void][GM.N]::NtResumeProcess($p.Handle) } catch {} }
    }
    $script:susp = $false
}
function Set-Qos($kbps) {
    try { Remove-NetQosPolicy -Name 'GameMaster Xbox' -PolicyStore ActiveStore -Confirm:$false -ErrorAction SilentlyContinue } catch {}
    if ($kbps -gt 0) {
        try { New-NetQosPolicy -Name 'GameMaster Xbox' -AppPathNameMatchCondition 'gamingservicesnet.exe' -ThrottleRateActionBitsPerSecond ([uint64]$kbps * 1000) -PolicyStore ActiveStore | Out-Null }
        catch { $script:err = "qos: $($_.Exception.Message)" }
    }
}
function Set-Do($mbps) {
    try {
        Import-Module DeliveryOptimization
        if ($mbps -le 0) { Set-DOMaxForegroundBandwidth -Reset; Set-DOMaxBackgroundBandwidth -Reset }
        else { $b = [uint32]($mbps * 125000); Set-DOMaxForegroundBandwidth -MaxForegroundBandwidth $b; Set-DOMaxBackgroundBandwidth -MaxBackgroundBandwidth $b }
    } catch { $script:err = "do: $($_.Exception.Message)" }
}

$deadline = (Get-Date).AddMinutes(15)
$c = Cmd
if ($c -eq 'suspend' -or $c -like 'duty *') {
    Log "$c (старт)"
    while ($true) {
        $c = Cmd
        if (-not ($c -eq 'suspend' -or $c -like 'duty *')) { break }
        if (-not (Fresh) -or (Get-Date) -gt $deadline) { $c = 'off (сам: нет подтверждения или 15 мин)'; break }
        if ($c -eq 'suspend') { Suspend-Dl; Start-Sleep -Milliseconds 500 }
        else {
            $pct = [int]($c.Split(' ')[1])
            Suspend-Dl; Start-Sleep -Milliseconds (10 * $pct)
            Resume-Dl;  Start-Sleep -Milliseconds (10 * (100 - $pct))
        }
    }
}
Resume-Dl
if ($c -like 'qos *') { Set-Qos ([int]$c.Split(' ')[1]) } else { Set-Qos 0 }
if ($c -like 'dl *') { Set-Do ([int]$c.Split(' ')[1]) } elseif ($c -like 'off*') { Set-Do 0 }
Log "$c$(if ($script:err) { ' ERROR: ' + $script:err })"
'@
    $body = $body.Replace('__VALUE__', $valueFile.Replace("'", "''")).Replace('__STATE__', $stateFile.Replace("'", "''"))
    Set-Content -Path (Join-Path $dir 'xbox_limit.ps1') -Value $body -Encoding UTF8

    $ps1 = Join-Path $dir 'xbox_limit.ps1'
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ps1`""
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'GameMaster XboxLimit' -TaskPath '\' -Action $action -Principal $principal -Settings $settings -Force | Out-Null

    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    $task = $svc.GetFolder('\').GetTask('GameMaster XboxLimit')
    $task.SetSecurityDescriptor("D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;FRFX;;;$UserSid)", 0)

    Set-Content -Path $valueFile -Value 'off' -Encoding ASCII -NoNewline
    Start-ScheduledTask -TaskName 'GameMaster XboxLimit'
    Start-Sleep -Seconds 5
    Write-Host ''
    Write-Host 'Готово: GameMaster теперь может притормаживать Xbox, пока фильм набирает запас.' -ForegroundColor Green
    if (Test-Path $stateFile) { Write-Host ("Проверка: " + (Get-Content $stateFile -Raw)) }
} catch {
    Write-Host ''
    Write-Host "Не получилось: $($_.Exception.Message)" -ForegroundColor Red
}
Write-Host ''
Read-Host 'Нажми Enter, чтобы закрыть'
