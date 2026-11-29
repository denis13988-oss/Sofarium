# Удаление Sofarium: останавливает его, убирает ярлыки, автозапуск, правило брандмауэра и (по желанию) настройки.
param([switch]$Quiet)
Add-Type -AssemblyName System.Windows.Forms
$Dest = Split-Path -Parent $MyInvocation.MyCommand.Path

# язык самой Windows: Get-UICulture в PowerShell показывает язык PowerShell, а не системы
try { $ui = (Add-Type -PassThru -Name GmLang -Namespace Gm -MemberDefinition '[DllImport("kernel32.dll")] public static extern ushort GetUserDefaultUILanguage();')::GetUserDefaultUILanguage() -band 0x3FF } catch { $ui = 0 }
$lang = switch ($ui) { 0x22 { 2 } 0x19 { 0 } 0x23 { 0 } default { 1 } }
function T([string]$ru, [string]$en, [string]$uk) { return @($ru, $en, $uk)[$lang] }
$caption = T "Удаление Sofarium" "Uninstall Sofarium" "Видалення Sofarium"
function Ask([string]$text) {
    if ($Quiet) { return $true }
    return [System.Windows.Forms.MessageBox]::Show($text, $caption, "YesNo", "Question") -eq "Yes"
}
if (-not (Test-Path (Join-Path $Dest "main.py"))) { exit 0 }
if (-not (Ask (T "Удалить Sofarium с этого компьютера?" "Remove Sofarium from this PC?" "Видалити Sofarium із цього комп'ютера?"))) { exit 0 }
$keep = -not (Ask (T "Удалить и настройки тоже (PIN, ник, свои аватарки и обои)?`n`n«Нет» — программа удалится, а настройки останутся на случай повторной установки." "Remove the settings too (PIN, nickname, your avatars and wallpapers)?`n`nNo — the program is removed, the settings stay in case you install it again." "Видалити й налаштування (PIN, нік, свої аватарки та шпалери)?`n`n«Ні» — програма видалиться, а налаштування залишаться на випадок повторного встановлення."))

# 1) остановить свои процессы
$root = $Dest.TrimEnd('\') + '\'
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) -or
    ($_.Name -match '^(python|pythonw|wscript)\.exe$' -and $_.CommandLine -and $_.CommandLine.IndexOf($root, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
} | ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch {} }
Start-Sleep 1

# 2) ярлыки, автозапуск, запись в списке программ
foreach ($n in "Sofarium", "GameMaster") {
    Remove-Item (Join-Path ([Environment]::GetFolderPath("Desktop")) "$n.lnk") -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path ([Environment]::GetFolderPath("Startup")) "$n.lnk") -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path ([Environment]::GetFolderPath("Programs")) "$n") -Recurse -Force -ErrorAction SilentlyContinue
}
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GameMaster" -Recurse -Force -ErrorAction SilentlyContinue

# 3) правило брандмауэра (Windows спросит разрешение администратора; отказ ничему не мешает)
try { Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -ArgumentList "-NoProfile", "-Command", "netsh advfirewall firewall delete rule name=`"GameMaster`" | Out-Null" } catch {}

# 4) файлы. Сам этот скрипт лежит в удаляемой папке, поэтому остаток стирает отдельная команда после выхода.
$code = @("runtime", "modules", "scripts", "tools", "GameMasterAndroid", "web\chars", "web\assets", "__pycache__")
foreach ($d in $code) { Remove-Item (Join-Path $Dest $d) -Recurse -Force -ErrorAction SilentlyContinue }
if ($keep) {
    foreach ($f in "main.py", "GameMaster.pyw", "start_silent.vbs", "gamemaster.apk", "GameMaster.ico", "gamemaster.png", "README.txt", "web\couch.html", "web\i18n.js", "web\spatial_nav.js") {
        Remove-Item (Join-Path $Dest $f) -Force -ErrorAction SilentlyContinue
    }
    Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c", "timeout /t 2 /nobreak >nul & del /f /q `"$(Join-Path $Dest 'uninstall.ps1')`""
} else {
    Remove-Item (Join-Path $env:LOCALAPPDATA "GameMaster") -Recurse -Force -ErrorAction SilentlyContinue   # профиль браузера экрана, кэш обложек
    Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c", "timeout /t 2 /nobreak >nul & rd /s /q `"$Dest`""
}
if (-not $Quiet) { [void][System.Windows.Forms.MessageBox]::Show((T "Sofarium удалён." "Sofarium has been removed." "Sofarium видалено."), $caption, "OK", "Information") }
