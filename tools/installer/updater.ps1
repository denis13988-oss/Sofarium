# Применяет скачанное и проверенное обновление (<папка программы>\_update\stage). Запускает его сам сервер из копии в %TEMP%.
# Не запустилась новая версия — возвращает старую. Настройки, аватарки и обои не трогает.
param([string]$Root, [string]$Version, [int]$Port = 5050, [int]$WaitSec = 90, [switch]$NoRegistry)
$ErrorActionPreference = "Stop"
$Root = $Root.TrimEnd('\')
$stage = Join-Path $Root "_update\stage"
$old = Join-Path $Root "_update\old"
$log = Join-Path $Root "update.log"
$whole = "modules", "scripts", "tools", "GameMasterAndroid", "runtime"     # папки с кодом заменяются целиком
function Log($m) { Add-Content -LiteralPath $log -Encoding UTF8 -Value ("{0:dd.MM.yyyy HH:mm:ss}  {1}" -f (Get-Date), $m) }
function Result($ok, $msg) {
    @{ ok = $ok; version = $Version; message = $msg; time = (Get-Date -Format s) } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $Root "update_result.json") -Encoding UTF8
}
function Stop-App {
    $r = $Root + '\'
    for ($i = 0; $i -lt 20; $i++) {
        $p = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessId -ne $PID -and (
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($r, [StringComparison]::OrdinalIgnoreCase)) -or
            ($_.Name -match '^(python|pythonw|wscript)\.exe$' -and $_.CommandLine -and $_.CommandLine.IndexOf($r, [StringComparison]::OrdinalIgnoreCase) -ge 0)) })
        if (-not $p.Count) { return }
        $p | ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force } catch {} }
        Start-Sleep -Milliseconds 500
    }
}
function Start-App { Start-Process wscript.exe -ArgumentList "`"$(Join-Path $Root 'start_silent.vbs')`"" -WorkingDirectory $Root }
function Wait-App($want) {
    $end = (Get-Date).AddSeconds($WaitSec)
    while ((Get-Date) -lt $end) {
        Start-Sleep -Seconds 2
        try {
            $s = Invoke-RestMethod "http://127.0.0.1:$Port/api/status" -TimeoutSec 3
            if (-not $want -or $s.version -eq $want) { return $true }
        } catch {}
    }
    return $false
}
function Move-Retry($from, $to) {
    for ($i = 0; ; $i++) {
        try { Move-Item -LiteralPath $from -Destination $to -Force; return } catch { if ($i -ge 20) { throw }; Start-Sleep -Milliseconds 500 }
    }
}
$done = New-Object System.Collections.ArrayList        # что поменяли: для отката
function Restore-Old {
    Stop-App
    for ($i = $done.Count - 1; $i -ge 0; $i--) {
        $x = $done[$i]
        if (Test-Path -LiteralPath $x.dst) { Remove-Item -LiteralPath $x.dst -Recurse -Force -ErrorAction SilentlyContinue }
        if ($x.bak) { Move-Retry $x.bak $x.dst }
    }
}
function Swap($rel) {
    $src = Join-Path $stage $rel; $dst = Join-Path $Root $rel; $bak = ""
    if (Test-Path -LiteralPath $dst) {
        $bak = Join-Path $old $rel
        New-Item -ItemType Directory -Force (Split-Path $bak) | Out-Null
        Move-Retry $dst $bak
    }
    [void]$done.Add(@{ dst = $dst; bak = $bak })
    New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
    Move-Retry $src $dst
}
try {
    if (-not (Test-Path -LiteralPath (Join-Path $stage "main.py"))) { throw "нет распакованного обновления" }
    Log "обновление до $Version"
    Stop-App
    if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Recurse -Force }
    New-Item -ItemType Directory -Force $old | Out-Null
    foreach ($d in $whole) { if (Test-Path -LiteralPath (Join-Path $stage $d)) { Swap $d } }
    # остальное — по файлам: рядом лежат настройки, свои аватарки и обои
    $base = (Get-Item -LiteralPath $stage).FullName
    foreach ($f in @(Get-ChildItem -LiteralPath $stage -Recurse -File)) { Swap $f.FullName.Substring($base.Length + 1) }
    Start-App
    if (-not (Wait-App $Version)) { throw "новая версия не запустилась" }
    if (-not $NoRegistry) {
        $uk = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GameMaster"
        if (Test-Path $uk) { Set-ItemProperty $uk DisplayVersion $Version }
    }
    Result $true "обновлено"
    Log "готово: $Version"
} catch {
    $e = $_.Exception.Message
    Log "не вышло: $e - возвращаю прежнюю версию"
    try { Restore-Old; Log "прежняя версия на месте" } catch { Log "откат: $($_.Exception.Message)" }
    Result $false $e
    Start-App
}
Remove-Item -LiteralPath (Join-Path $Root "_update") -Recurse -Force -ErrorAction SilentlyContinue
