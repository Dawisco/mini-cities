param(
    [string]$CityId = "",
    [string]$Queue = "",
    [string]$StartTime = "23:00",
    [string]$Cutoff = "06:30",
    [int]$MaxHours = 9,
    [string]$TaskName = "",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

if ($Unregister) {
    if ([string]::IsNullOrWhiteSpace($TaskName)) {
        if ([string]::IsNullOrWhiteSpace($CityId)) {
            throw "Specify -CityId or -TaskName with -Unregister."
        }
        $TaskName = "MiniCities_NightBatch_$CityId"
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Unregistered scheduled task: $TaskName"
    exit 0
}

if ([string]::IsNullOrWhiteSpace($Queue)) {
    throw "Specify -Queue (path to city night_queue.json, e.g. projects/atlanta_itp/night_queue.json)."
}

$QueueFull = if ([System.IO.Path]::IsPathRooted($Queue)) { $Queue } else { Join-Path $RepoRoot $Queue }
if (-not (Test-Path -LiteralPath $QueueFull)) {
    throw "Queue file not found: $QueueFull"
}

$QueueData = Get-Content -LiteralPath $QueueFull -Raw | ConvertFrom-Json
$QueueCityId = [string]$QueueData.city_id
if ([string]::IsNullOrWhiteSpace($QueueCityId)) {
    throw "Queue file missing required 'city_id' field: $QueueFull"
}

if (-not [string]::IsNullOrWhiteSpace($CityId)) {
    if ($CityId -cne $QueueCityId) {
        throw "CityId mismatch: -CityId '$CityId' does not match queue city_id '$QueueCityId'."
    }
} else {
    $CityId = $QueueCityId
}

if ($CityId -notmatch '^[a-z0-9][a-z0-9_-]{0,63}$') {
    throw "Invalid CityId '$CityId': must match ^[a-z0-9][a-z0-9_-]{0,63}$."
}

if ([string]::IsNullOrWhiteSpace($TaskName)) {
    $TaskName = "MiniCities_NightBatch_$CityId"
}

$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python venv executable not found: $PythonExe"
}

$ScriptArgs = "rendering\run_night_batch.py --queue `"$Queue`" --window-start $StartTime --cutoff $Cutoff"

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
    -Description "Mini Cities ($CityId) overnight unattended Blender tile batch renderer" `
    -Force | Out-Null

$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Output "Registered '$TaskName' ($CityId, $StartTime daily, cutoff $Cutoff, queue $Queue)"
Write-Output "NextRunTime: $($info.NextRunTime)"
