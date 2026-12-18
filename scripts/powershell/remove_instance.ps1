#Requires -Version 5.1
<#
.SYNOPSIS
    Remove a named gateway instance (e.g. pr-42) from this machine.
.DESCRIPTION
    Stops and removes the instance's Windows services, firewall rules and scheduled
    tasks, then deletes its install folder. Refuses to run without an InstanceSuffix
    so it can never remove the standard install.
    Executed on the Arc-enabled VM via an Arc Run Command.
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^(-[A-Za-z0-9]+)+$')]
    [string]$InstanceSuffix,

    [Parameter(Mandatory)]
    [string]$BaseInstallPath
)

$ErrorActionPreference = "Stop"

$standardPath = "C:\Program Files\NHS\ManageBreastScreeningGateway"
if ($BaseInstallPath.TrimEnd('\') -eq $standardPath) {
    throw "Refusing to remove the standard install at $BaseInstallPath"
}
if (-not $BaseInstallPath.StartsWith("$standardPath\")) {
    throw "BaseInstallPath must be a subfolder of $standardPath"
}

$nssmExe = Get-Command nssm.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source

foreach ($name in "Gateway-Relay", "Gateway-PACS", "Gateway-MWL", "Gateway-Upload", "Gateway-Emulator") {
    $svcName = "$name$InstanceSuffix"
    if (-not (Get-Service -Name $svcName -ErrorAction SilentlyContinue)) { continue }
    Write-Output "Removing service $svcName"
    Stop-Service -Name $svcName -Force -ErrorAction SilentlyContinue
    if ($nssmExe) { & $nssmExe remove $svcName confirm 2>&1 | Out-Null } else { & sc.exe delete $svcName | Out-Null }
}

# Stopping a service can leave its python processes holding .pyd/.dll files in the venv
# open, which blocks deletion. Stop anything still running from the instance folder.
function Stop-InstanceProcesses {
    $prefix = "$BaseInstallPath\"
    $self = $PID
    foreach ($proc in Get-CimInstance Win32_Process) {
        if ($proc.ProcessId -eq $self) { continue }
        $match = ($proc.ExecutablePath -and $proc.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) -or
                 ($proc.CommandLine -and $proc.CommandLine.IndexOf($BaseInstallPath, [StringComparison]::OrdinalIgnoreCase) -ge 0)
        if ($match) {
            Write-Output "Stopping process $($proc.Name) (PID $($proc.ProcessId))"
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
}

Stop-InstanceProcesses
foreach ($rule in "Rubie Gateway MWL", "Rubie Gateway PACS") {
    Get-NetFirewallRule -DisplayName "$rule$InstanceSuffix" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
}

foreach ($task in "Gateway-MWL-Maintenance", "Gateway-PACS-Maintenance", "Gateway-Logs-Maintenance") {
    Unregister-ScheduledTask -TaskName "$task$InstanceSuffix" -Confirm:$false -ErrorAction SilentlyContinue
}

if (Test-Path $BaseInstallPath) {
    Write-Output "Deleting $BaseInstallPath"
    # The `current` junction must be removed first so Remove-Item doesn't follow it
    $junction = Join-Path $BaseInstallPath "current"
    if (Test-Path $junction) { (Get-Item $junction).Delete() }
    # Handles can take a moment to release after the processes exit, so retry.
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        try {
            Remove-Item -Path $BaseInstallPath -Recurse -Force -Confirm:$false
            break
        } catch {
            if ($attempt -eq 5) { throw }
            Write-Output "Delete failed (attempt $attempt): $($_.Exception.Message) - retrying in 5s"
            Start-Sleep -Seconds 5
            Stop-InstanceProcesses
        }
    }
}

Write-Output "Instance $InstanceSuffix removed"
