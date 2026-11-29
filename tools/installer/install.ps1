# Установщик Sofarium. Запускается из Sofarium-Setup.exe (рядом лежит payload.zip) или из распакованного архива.
# Ставит в %LOCALAPPDATA%\Programs\GameMaster (права администратора не нужны), делает ярлыки, по желанию — автозапуск
# и правило брандмауэра (единственный шаг, где Windows спросит разрешение администратора).
#   -Quiet      без вопросов (на всё «да»)
#   -FilesOnly  только распаковать файлы в -Dest: без ярлыков, реестра, автозапуска, брандмауэра и запуска (для проверки сборки)
param([string]$Payload = "", [switch]$Quiet, [string]$Dest = "", [switch]$FilesOnly)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$AppName = "Sofarium"
$Version = "@VERSION@"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Payload) { $Payload = Join-Path $here "payload.zip" }
if (-not $Dest) { $Dest = Join-Path $env:LOCALAPPDATA "Programs\GameMaster" }

# язык самой Windows: Get-UICulture в PowerShell показывает язык PowerShell, а не системы
try { $ui = (Add-Type -PassThru -Name GmLang -Namespace Gm -MemberDefinition '[DllImport("kernel32.dll")] public static extern ushort GetUserDefaultUILanguage();')::GetUserDefaultUILanguage() -band 0x3FF } catch { $ui = 0 }
$lang = switch ($ui) { 0x22 { 2 } 0x19 { 0 } 0x23 { 0 } default { 1 } }
function T([string]$ru, [string]$en, [string]$uk) { return @($ru, $en, $uk)[$lang] }
$caption = T "Установка Sofarium" "Sofarium Setup" "Встановлення Sofarium"
function Ask([string]$text, [string]$title = $caption) {
    if ($Quiet) { return $true }
    return [System.Windows.Forms.MessageBox]::Show($text, $title, "YesNo", "Question") -eq "Yes"
}
function Say([string]$text, [string]$icon = "Information") {
    if ($Quiet) { Write-Host $text; return }
    [void][System.Windows.Forms.MessageBox]::Show($text, $caption, "OK", $icon)
}
function New-Shortcut([string]$path, [string]$target, [string]$arguments, [string]$descr) {
    $dir = Split-Path -Parent $path
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
    $sh = New-Object -ComObject WScript.Shell
    $lnk = $sh.CreateShortcut($path)
    $lnk.TargetPath = $target
    $lnk.Arguments = $arguments
    $lnk.WorkingDirectory = $Dest
    $lnk.IconLocation = (Join-Path $Dest "GameMaster.ico")
    $lnk.Description = $descr
    $lnk.Save()
}
function Stop-Sofarium {
    # останавливаем только свои процессы — те, что запущены из папки установки
    $root = $Dest.TrimEnd('\') + '\'
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) -or
        ($_.Name -match '^(python|pythonw|wscript)\.exe$' -and $_.CommandLine -and $_.CommandLine.IndexOf($root, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
    } | ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch {} }
    Start-Sleep -Milliseconds 800
}

try {
    if (-not (Test-Path $Payload)) { throw (T "Не найден файл payload.zip рядом с установщиком." "payload.zip was not found next to the installer." "Не знайдено файл payload.zip поруч із встановлювачем.") }
    $update = Test-Path (Join-Path $Dest "main.py")
    $q = if ($update) { T "Sofarium уже установлен. Обновить до версии $Version?`n`nНастройки, PIN, свои аватарки и обои сохранятся." "Sofarium is already installed. Update to version $Version?`n`nSettings, PIN, your avatars and wallpapers will be kept." "Sofarium уже встановлено. Оновити до версії $Version?`n`nНалаштування, PIN, твої аватарки та шпалери збережуться." }
         else { T "Установить Sofarium $Version на этот компьютер?`n`nПапка: $Dest`nПрава администратора не нужны." "Install Sofarium $Version on this PC?`n`nFolder: $Dest`nAdministrator rights are not required." "Встановити Sofarium $Version на цей комп'ютер?`n`nПапка: $Dest`nПрава адміністратора не потрібні." }
    if (-not (Ask $q)) { exit 0 }

    # окно «подожди» на время распаковки
    $form = $null
    if (-not $Quiet) {
        $form = New-Object System.Windows.Forms.Form
        $form.Text = $caption; $form.Size = New-Object System.Drawing.Size(420, 130)
        $form.StartPosition = "CenterScreen"; $form.FormBorderStyle = "FixedDialog"; $form.ControlBox = $false; $form.TopMost = $true
        $lbl = New-Object System.Windows.Forms.Label
        $lbl.Text = T "Копирую файлы, это займёт около минуты…" "Copying files, this takes about a minute…" "Копіюю файли, це займе близько хвилини…"; $lbl.AutoSize = $true; $lbl.Location = New-Object System.Drawing.Point(20, 18)
        $bar = New-Object System.Windows.Forms.ProgressBar
        $bar.Style = "Marquee"; $bar.Size = New-Object System.Drawing.Size(365, 20); $bar.Location = New-Object System.Drawing.Point(20, 48)
        $form.Controls.AddRange(@($lbl, $bar)); $form.Show(); $form.Refresh()
    }

    Stop-Sofarium
    New-Item -ItemType Directory -Force $Dest | Out-Null
    # при обновлении убираем старый код (настройки и свои файлы лежат отдельно и не трогаются)
    foreach ($d in "runtime", "modules", "scripts", "tools", "GameMasterAndroid") {
        $p = Join-Path $Dest $d
        if (Test-Path $p) { Remove-Item $p -Recurse -Force -ErrorAction SilentlyContinue }
    }

    # распаковка в фоне, чтобы окно не «зависало»
    $job = Start-Job -ScriptBlock {
        param($zip, $dest)
        $tar = Join-Path $env:WINDIR "System32\tar.exe"
        if (-not (Test-Path $tar)) { $tar = Join-Path $env:WINDIR "Sysnative\tar.exe" }
        if (Test-Path $tar) {
            & $tar -xf $zip -C $dest
            if ($LASTEXITCODE -ne 0) { throw "tar: код $LASTEXITCODE" }
        } else {
            Expand-Archive -LiteralPath $zip -DestinationPath $dest -Force
        }
    } -ArgumentList $Payload, $Dest
    while ($job.State -eq "Running") { Start-Sleep -Milliseconds 150; [System.Windows.Forms.Application]::DoEvents() }
    $err = $job.ChildJobs[0].JobStateInfo.Reason
    Receive-Job $job -ErrorAction SilentlyContinue | Out-Null
    Remove-Job $job -Force
    if ($err) { throw ((T "Не удалось распаковать файлы" "Could not unpack the files" "Не вдалося розпакувати файли") + ": $($err.Message)") }
    if (-not (Test-Path (Join-Path $Dest "runtime\python.exe"))) { throw (T "После распаковки нет runtime\python.exe — архив повреждён." "runtime\python.exe is missing after unpacking — the archive is damaged." "Після розпакування немає runtime\python.exe — архів пошкоджено.") }
    if ($form) { $form.Close() }
    if ($FilesOnly) { Write-Host "files only: $Dest"; exit 0 }

    $pyw = Join-Path $Dest "runtime\pythonw.exe"
    $desktop = [Environment]::GetFolderPath("Desktop")
    $menu = Join-Path ([Environment]::GetFolderPath("Programs")) $AppName
    New-Shortcut (Join-Path $desktop "Sofarium.lnk") $pyw "`"$(Join-Path $Dest 'GameMaster.pyw')`"" (T "Sofarium — экран с дивана и пульт с телефона" "Sofarium — couch screen and phone remote" "Sofarium — екран для дивана і пульт із телефона")
    New-Shortcut (Join-Path $menu "Sofarium.lnk") $pyw "`"$(Join-Path $Dest 'GameMaster.pyw')`"" (T "Sofarium — экран с дивана и пульт с телефона" "Sofarium — couch screen and phone remote" "Sofarium — екран для дивана і пульт із телефона")
    New-Shortcut (Join-Path $menu ((T "Удалить Sofarium" "Uninstall Sofarium" "Видалити Sofarium") + ".lnk")) "powershell.exe" "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $Dest 'uninstall.ps1')`"" (T "Удалить Sofarium" "Uninstall Sofarium" "Видалити Sofarium")

    # запись в «Установленные приложения» (для текущего пользователя)
    $uk = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GameMaster"
    New-Item -Path $uk -Force | Out-Null
    Set-ItemProperty $uk DisplayName "Sofarium"
    Set-ItemProperty $uk DisplayVersion $Version
    Set-ItemProperty $uk Publisher "Sofarium"
    Set-ItemProperty $uk InstallLocation $Dest
    Set-ItemProperty $uk DisplayIcon (Join-Path $Dest "GameMaster.ico")
    Set-ItemProperty $uk UninstallString "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $Dest 'uninstall.ps1')`""
    Set-ItemProperty $uk NoModify 1 -Type DWord
    Set-ItemProperty $uk NoRepair 1 -Type DWord

    # автозапуск сервера вместе с Windows (сам экран при включении не всплывает, пока не включишь это в настройках)
    $startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Sofarium.lnk"
    # прежнее имя программы: убираем свои старые ярлыки, чтобы не двоились
    $oldStartup = Join-Path ([Environment]::GetFolderPath("Startup")) "GameMaster.lnk"
    $hadStartup = (Test-Path $startup) -or (Test-Path $oldStartup)
    if (Test-Path $oldStartup) { Remove-Item $oldStartup -Force -ErrorAction SilentlyContinue }
    Remove-Item (Join-Path $desktop "GameMaster.lnk") -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path ([Environment]::GetFolderPath("Programs")) "GameMaster") -Recurse -Force -ErrorAction SilentlyContinue
    if ($update -and $hadStartup) {
        New-Shortcut $startup "wscript.exe" "`"$(Join-Path $Dest 'start_silent.vbs')`"" (T "Sofarium (тихий запуск)" "Sofarium (silent start)" "Sofarium (тихий запуск)")
    } elseif (Ask (T "Запускать Sofarium вместе с Windows?`n`nТогда пульт с телефона и геймпад работают сразу после включения компьютера. Программа сидит в фоне и почти не ест ресурсов." "Start Sofarium with Windows?`n`nThen the phone remote and the gamepad work right after the PC turns on. The program stays in the background and uses almost no resources." "Запускати Sofarium разом із Windows?`n`nТоді пульт із телефона й геймпад працюють одразу після ввімкнення комп'ютера. Програма працює у фоні й майже не споживає ресурсів.")) {
        New-Shortcut $startup "wscript.exe" "`"$(Join-Path $Dest 'start_silent.vbs')`"" (T "Sofarium (тихий запуск)" "Sofarium (silent start)" "Sofarium (тихий запуск)")
    }

    # брандмауэр: без правила телефон не увидит компьютер. Разрешаем только устройства из своей же сети.
    $fwOk = $false
    $py = Join-Path $Dest "runtime\python.exe"
    if (Ask (T "Разрешить Sofarium принимать подключения от телефона в домашней сети?`n`nСейчас Windows спросит разрешение администратора — нажми «Да». Доступ открывается только устройствам из твоей же сети Wi-Fi и только для Sofarium." "Allow Sofarium to accept connections from your phone on the home network?`n`nWindows will now ask for administrator permission — press Yes. Access is opened only to devices on your own network and only for Sofarium." "Дозволити Sofarium приймати підключення від телефона в домашній мережі?`n`nЗараз Windows запитає дозвіл адміністратора — натисни «Так». Доступ відкривається лише пристроям із твоєї мережі Wi-Fi і лише для Sofarium.")) {
        $cmd = "netsh advfirewall firewall delete rule name=`"GameMaster`" | Out-Null; " +
               "netsh advfirewall firewall add rule name=`"GameMaster`" dir=in action=allow program=`"$py`" enable=yes profile=any remoteip=localsubnet | Out-Null"
        try {
            $p = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList "-NoProfile", "-Command", $cmd
            $fwOk = ($p.ExitCode -eq 0)
        } catch { $fwOk = $false }
    }

    $msg = T "Sofarium установлен.`n`n• Ярлык «Sofarium» — на рабочем столе.`n• Телефон (Android): поставь приложение Sofarium.apk. Адрес компьютера и PIN: Sofarium → ⚙ Настройки → «Телефон»." "Sofarium is installed.`n`n• The Sofarium shortcut is on the desktop.`n• Phone (Android): install Sofarium.apk. PC address and PIN: Sofarium → ⚙ Settings → Phone." "Sofarium встановлено.`n`n• Ярлик «Sofarium» — на робочому столі.`n• Телефон (Android): установи застосунок Sofarium.apk. Адреса комп'ютера й PIN: Sofarium → ⚙ Налаштування → «Телефон»."
    if (-not $fwOk) { $msg += T "`n`nБрандмауэр не настроен. Когда Windows спросит про «python.exe» — нажми «Разрешить доступ», иначе телефон не подключится." "`n`nThe firewall is not configured. When Windows asks about python.exe, press Allow access, otherwise the phone will not connect." "`n`nБрандмауер не налаштовано. Коли Windows запитає про «python.exe» — натисни «Дозволити доступ», інакше телефон не підключиться." }
    Say $msg
    if (Ask (T "Запустить Sofarium сейчас?" "Start Sofarium now?" "Запустити Sofarium зараз?")) { Start-Process $pyw -ArgumentList "`"$(Join-Path $Dest 'GameMaster.pyw')`"" -WorkingDirectory $Dest }
} catch {
    if ($form) { try { $form.Close() } catch {} }
    Say ((T "Установка не удалась:" "Installation failed:" "Встановлення не вдалося:") + "`n" + $_.Exception.Message) "Error"
    exit 1
}
