#Requires -Version 5.1
<#
.SYNOPSIS
    Disconnect this machine from Azure Arc and uninstall the Connected Machine agent.
.DESCRIPTION
    The final on-machine step of decommissioning a gateway
    (see docs/deployment/runbooks/decommission.md). Intended to be executed
    remotely via `az connectedmachine run-command create`.

    Disconnecting kills the run-command channel itself, so the work is handed
    to a detached scheduled task that starts after a short delay, letting this
    run-command report back first. `azcmagent disconnect --force-local-only`
    removes the local Arc state without needing an Azure credential; the Azure
    resource is deleted separately afterwards with `az connectedmachine delete`.

    The task's outcome is logged to
    C:\Program Files\ArcDecommission\arc-decommission.log; "done" is appended
    only when the disconnect and the agent uninstall both succeeded. On
    success the payload then unregisters its own scheduled task and deletes
    itself, leaving only the log.
#>

$ErrorActionPreference = "Stop"

Write-Host "Hostname: $(hostname)"
Write-Host "Remaining Gateway services (expect none):"
Get-Service Gateway-* -ErrorAction SilentlyContinue |
    Format-Table Name, Status -AutoSize | Out-String | Write-Host
Write-Host "Install dir still present (expect False): $(Test-Path 'C:\Program Files\NHS\ManageBreastScreeningGateway')"

# Stage the payload under Program Files: its ACL already restricts writes to
# administrators, so there is no window in which an unprivileged local user
# could pre-create, open, or overwrite the file that later runs as SYSTEM
# (unlike ProgramData or Windows\Temp, where a predictable path is exposed).
$stageDir = "C:\Program Files\ArcDecommission"
if (Test-Path $stageDir) { Remove-Item $stageDir -Recurse -Force }
New-Item -ItemType Directory -Path $stageDir | Out-Null

$script = Join-Path $stageDir "arc-decommission.ps1"
@'
$log = "C:\Program Files\ArcDecommission\arc-decommission.log"
try {
    $ErrorActionPreference = "Stop"
    Start-Sleep -Seconds 20

    # In PowerShell 5.1, redirected native stderr can surface as terminating
    # errors under Stop; judge azcmagent by its exit code alone.
    $ErrorActionPreference = "Continue"
    & "$env:ProgramFiles\AzureConnectedMachineAgent\azcmagent.exe" disconnect --force-local-only *>> $log
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE -ne 0) { throw "azcmagent disconnect exited with $LASTEXITCODE" }

    $apps = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*" |
        Where-Object { $_.DisplayName -eq "Azure Connected Machine Agent" }
    foreach ($app in $apps) {
        $p = Start-Process msiexec.exe -ArgumentList "/x $($app.PSChildName) /qn /norestart" -Wait -PassThru
        # 3010 = success, reboot required
        if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) {
            throw "msiexec /x $($app.PSChildName) exited with $($p.ExitCode)"
        }
    }

    "done $(Get-Date -Format o)" | Add-Content $log
} catch {
    "FAILED: $_ $(Get-Date -Format o)" | Add-Content $log
    exit 1
}

# Success: tidy up after ourselves, keeping only the log as the record of the
# outcome.
Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "ArcDecommission" -Confirm:$false -ErrorAction SilentlyContinue
'@ | Set-Content -Path $script -Encoding ASCII

# Register and start via the ScheduledTasks cmdlets (as deploy.ps1 does): the
# argument string is stored in the task definition structurally, so the space
# in the staged path survives, and failures throw under
# $ErrorActionPreference = "Stop". No trigger — the task runs on demand only.
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`""
Register-ScheduledTask `
    -TaskName "ArcDecommission" `
    -Action $action `
    -User "SYSTEM" `
    -RunLevel Highest `
    -Force | Out-Null
Start-ScheduledTask -TaskName "ArcDecommission"

Write-Host ""
Write-Host "Detached disconnect+uninstall task started; the machine will leave Azure Arc in ~20 seconds."
Write-Host "Outcome is logged on the machine at 'C:\Program Files\ArcDecommission\arc-decommission.log'."
