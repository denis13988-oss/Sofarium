# Ждёт окно приложения Xbox и нажимает кнопку «XBOX mode» (справа сверху).
# Если режим уже включён (видна кнопка «Exit XBOX mode»), ничего не делает.
# Запускается GameMaster в фоне после открытия Xbox.
param([int]$TimeoutSec = 30)

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$btnCond = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)

$deadline = (Get-Date).AddSeconds($TimeoutSec)
while ((Get-Date) -lt $deadline) {
    $win = $A::RootElement.FindAll($Scope::Children, [System.Windows.Automation.Condition]::TrueCondition) |
        Where-Object { $_.Current.Name -match '^\s*xbox\s*$' } | Select-Object -First 1
    if ($win) {
        $buttons = $win.FindAll($Scope::Descendants, $btnCond)
        foreach ($b in $buttons) {
            $n = $b.Current.Name
            if ($n -match '(?i)(exit|выйти|выход).*xbox') { Write-Output "already"; exit 0 }
        }
        foreach ($b in $buttons) {
            $n = $b.Current.Name
            if ($n -match '(?i)xbox\s*(mode|режим)|режим\s*xbox') {
                try {
                    $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                    Write-Output "invoked: $n"
                    exit 0
                } catch { }
            }
        }
    }
    Start-Sleep -Milliseconds 700
}
Write-Output "timeout"
exit 1
