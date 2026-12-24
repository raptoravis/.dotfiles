using namespace System.Windows.Automation

# Invoke the same action as Profiles > Reactivate Profiles. Do not update subscriptions
# or reload the old generated YAML directly into Mihomo.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

$title = [PropertyCondition]::new([AutomationElement]::NameProperty, 'Clash Verge')
function Find-VergeWindow {
    [AutomationElement]::RootElement.FindAll([TreeScope]::Children, $title) | Where-Object {
        (Get-Process -Id $_.Current.ProcessId).ProcessName -eq 'clash-verge'
    } | Select-Object -First 1
}

$window = Find-VergeWindow
if (-not $window) {
    # Running in the tray with the main window closed: relaunching hands off to the single instance, which reopens it.
    $exe = (Get-Process -Name 'clash-verge' -ErrorAction SilentlyContinue | Select-Object -First 1).Path
    if ($exe) {
        Start-Process -FilePath $exe
        for ($i = 0; $i -lt 25 -and -not $window; $i++) {
            Start-Sleep -Milliseconds 200
            $window = Find-VergeWindow
        }
    }
}
if (-not $window) {
    throw 'Clash Verge window unavailable.'
}

$buttons = [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Button)
function Find-VergeButton([string[]]$Names) {
    $window.FindAll([TreeScope]::Descendants, $buttons) | Where-Object {
        ($_.Current.Name -replace '\s', '') -in $Names -and $_.Current.IsEnabled
    } | Select-Object -First 1
}

$labels = '重新激活订阅', '重新啟用訂閱', 'ReactivateProfiles'
$action = Find-VergeButton $labels
if (-not $action) {
    $profiles = Find-VergeButton @('订阅', '訂閱', 'Profiles')
    if (-not $profiles) {
        throw 'Clash Verge Profiles button unavailable.'
    }
    $profiles.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
    for ($i = 0; $i -lt 25 -and -not $action; $i++) {
        Start-Sleep -Milliseconds 200
        $action = Find-VergeButton $labels
    }
}
if (-not $action) {
    throw 'Clash Verge Reactivate Profiles button unavailable.'
}
$action.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
