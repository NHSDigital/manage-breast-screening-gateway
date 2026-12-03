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
    C:\ProgramData\ArcDecommission\arc-decommission.log; "done" is appended
    only when the disconnect and the agent uninstall both succeeded.
#>

$ErrorActionPreference = "Stop"

Write-Host "Hostname: $(hostname)"
Write-Host "Remaining Gateway services (expect none):"
Get-Service Gateway-* -ErrorAction SilentlyContinue |
    Format-Table Name, Status -AutoSize | Out-String | Write-Host
Write-Host "Install dir still present (expect False): $(Test-Path 'C:\Program Files\NHS\ManageBreastScreeningGateway')"

# Stage the payload in a directory writable only by SYSTEM and Administrators
# (granted by SID so the ACL is locale-independent). A predictable path in a
# world-writable directory would let an unprivileged local user plant or keep
# a handle on the file that later runs as SYSTEM.
$stageDir = "C:\ProgramData\ArcDecommission"
if (Test-Path $stageDir) { Remove-Item $stageDir -Recurse -Force }
New-Item -ItemType Directory -Path $stageDir | Out-Null
icacls $stageDir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "icacls on $stageDir failed with exit code $LASTEXITCODE" }

$script = Join-Path $stageDir "arc-decommission.ps1"
@'
$log = "C:\ProgramData\ArcDecommission\arc-decommission.log"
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
'@ | Set-Content -Path $script -Encoding ASCII

schtasks /Create /TN "ArcDecommission" /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script" /SC ONCE /ST 00:00 /RU SYSTEM /F | Out-Null
if ($LASTEXITCODE -ne 0) { throw "schtasks /Create failed with exit code $LASTEXITCODE" }
schtasks /Run /TN "ArcDecommission" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "schtasks /Run failed with exit code $LASTEXITCODE" }

Write-Host ""
Write-Host "Detached disconnect+uninstall task started; the machine will leave Azure Arc in ~20 seconds."
Write-Host "Outcome is logged on the machine at C:\ProgramData\ArcDecommission\arc-decommission.log."
