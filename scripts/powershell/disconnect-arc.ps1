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
#>

Write-Host "Hostname: $(hostname)"
Write-Host "Remaining Gateway services (expect none):"
Get-Service Gateway-* -ErrorAction SilentlyContinue |
    Format-Table Name, Status -AutoSize | Out-String | Write-Host
Write-Host "Install dir still present (expect False): $(Test-Path 'C:\Program Files\NHS\ManageBreastScreeningGateway')"

$script = "C:\Windows\Temp\arc-decommission.ps1"
@'
Start-Sleep -Seconds 20
& "$env:ProgramFiles\AzureConnectedMachineAgent\azcmagent.exe" disconnect --force-local-only *> C:\Windows\Temp\arc-decommission.log
$apps = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*" |
    Where-Object { $_.DisplayName -eq "Azure Connected Machine Agent" }
foreach ($app in $apps) {
    Start-Process msiexec.exe -ArgumentList "/x $($app.PSChildName) /qn /norestart" -Wait
}
"done $(Get-Date -Format o)" | Add-Content C:\Windows\Temp\arc-decommission.log
'@ | Set-Content -Path $script -Encoding ASCII

schtasks /Create /TN "ArcDecommission" /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script" /SC ONCE /ST 00:00 /RU SYSTEM /F | Out-Null
schtasks /Run /TN "ArcDecommission" | Out-Null

Write-Host ""
Write-Host "Detached disconnect+uninstall task started; the machine will leave Azure Arc in ~20 seconds."
