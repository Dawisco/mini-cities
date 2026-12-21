param(
    [string]$StartTime = "23:00",
    [string]$Cutoff = "12:00",
    [int]$MaxHours = 14,
    [string]$TaskName = "MiniCities_NightBatch",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Unregistered scheduled task: $TaskName"
    exit 0
}

$RepoRoot = "C:\Users\david\OneDrive\Desktop\Tiny World"
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$ScriptArgs = "rendering\run_night_batch.py --cutoff $Cutoff"

if (-not (Test-Path $PythonExe)) {
    throw "Python venv executable not found: $PythonExe"
}

$action = New-ScheduledTaskAction -Execute $PythonExe -Argument $ScriptArgs -WorkingDirectory $RepoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $StartTime
$settings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours $MaxHours) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Mini Cities overnight unattended Blender tile batch renderer" `
    -Force | Out-Null

$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Output "Registered '$TaskName' ($StartTime daily, cutoff $Cutoff)"
Write-Output "NextRunTime: $($info.NextRunTime)"
