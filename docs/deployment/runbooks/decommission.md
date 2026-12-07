# Decommission Runbook

> **Scripts**: `scripts/powershell/cleanup.ps1`, `scripts/powershell/disconnect-arc.ps1`
> **When to use**: Permanently retiring a gateway machine (hardware replaced, site offboarded, old installation superseded)
> **Destructive**: Yes — removes the gateway, all local data, and the machine's Azure Arc registration

---

## Before you start

- [ ] Confirm the machine is no longer serving clinics and the unit knows it is being retired.
- [ ] Confirm no local data is needed.
- [ ] Identify the exact Arc resource name — there may be more than one machine per trust.

  ```bash
  az connectedmachine list -g rg-mbsgw-<env>-uks-arc-enabled-servers -o table
  ```

- [ ] PIM role activated on the gateway spoke subscription (same access as [onboarding](onboard-hospital-vm.md)).

Set up the identifiers used throughout:

```bash
MACHINE="<arc-machine-name>"                          # e.g. gw-<trust>-<ods>-01
RG="rg-mbsgw-<env>-uks-arc-enabled-servers"
LOCATION="uksouth"
```

## 1. Remove the gateway from the machine

Run the standard [cleanup](cleanup.md) remotely — it stops and deletes the
`Gateway-*` services and removes the installation directory, including the
local data store and database:

```bash
az connectedmachine run-command create \
  --machine-name "$MACHINE" --resource-group "$RG" --location "$LOCATION" \
  --run-command-name decom-cleanup \
  --script "$(cat scripts/powershell/cleanup.ps1)" \
  --query "{output: instanceView.output, error: instanceView.error}" -o json

az connectedmachine run-command delete \
  --machine-name "$MACHINE" --resource-group "$RG" \
  --run-command-name decom-cleanup --yes
```

Verify:

```bash
az connectedmachine run-command create \
  --machine-name "$MACHINE" --resource-group "$RG" --location "$LOCATION" \
  --run-command-name decom-check \
  --script "Get-Service Gateway-* -ErrorAction SilentlyContinue | Format-Table Name, Status; \"Install dir present: \$(Test-Path 'C:\Program Files\NHS\ManageBreastScreeningGateway')\"" \
  --query "{output: instanceView.output, error: instanceView.error}" -o json

az connectedmachine run-command delete \
  --machine-name "$MACHINE" --resource-group "$RG" \
  --run-command-name decom-check --yes
```

### If the cleanup run-command hangs

If there is no progress after ~10 minutes:

1. Terminate it by deleting the run-command resource (as in the delete
   commands above).
2. Check what is left with the verify snippet above.
3. Remove the directory with native `rmdir`:

   ```bash
   az connectedmachine run-command create \
     --machine-name "$MACHINE" --resource-group "$RG" --location "$LOCATION" \
     --run-command-name decom-rmdir \
     --script "cmd /c 'rmdir /s /q \"C:\Program Files\NHS\ManageBreastScreeningGateway\"'; \"Install dir present: \$(Test-Path 'C:\Program Files\NHS\ManageBreastScreeningGateway')\"" \
     --query "{output: instanceView.output, error: instanceView.error}" -o json

   az connectedmachine run-command delete \
     --machine-name "$MACHINE" --resource-group "$RG" \
     --run-command-name decom-rmdir --yes
   ```

## 2. Remove Arc extensions

Delete the machine's extensions while the agent is still connected, so
they uninstall cleanly from the machine (typically
`AzureMonitorWindowsAgent`; list first):

```bash
az connectedmachine extension list \
  --machine-name "$MACHINE" --resource-group "$RG" --query "[].name" -o tsv

az connectedmachine extension delete \
  --machine-name "$MACHINE" --resource-group "$RG" --name <extension-name> --yes
```

## 3. Disconnect the machine from Arc

`scripts/powershell/disconnect-arc.ps1` runs `azcmagent disconnect
--force-local-only` and uninstalls the Connected Machine agent, via a detached
scheduled task:

```bash
az connectedmachine run-command create \
  --machine-name "$MACHINE" --resource-group "$RG" --location "$LOCATION" \
  --run-command-name decom-disconnect \
  --script "$(cat scripts/powershell/disconnect-arc.ps1)" \
  --query "{output: instanceView.output, error: instanceView.error}" -o json
```

The machine leaves Arc ~20 seconds after the command reports back. Two ways to
confirm the **disconnect**:

- Immediately: a follow-up `run-command delete` failing with
  `HCRP400: not connected`. The stray run-command resource is removed with
  the machine in the next step.
- After 15–30 minutes (the Azure-side status only changes once the agent's
  heartbeat times out):

  ```bash
  az connectedmachine show --name "$MACHINE" --resource-group "$RG" \
    --query status -o tsv   # expect: Disconnected
  ```

Neither confirms the agent **uninstall**, which runs after the disconnect and
whose only record is the local log at
`C:\Program Files\ArcDecommission\arc-decommission.log` (`done` is appended
only when both steps succeeded; on success the payload removes its own
scheduled task and script, leaving only the log).

If the machine will be wiped or disposed of, a failed uninstall is moot: the
agent is disconnected and cannot reconnect without re-onboarding credentials.
If the trust is keeping the machine **without** reimaging it, arrange console
access before this step, and have trust staff confirm the `done` log entry (or
remove "Azure Connected Machine Agent" from installed apps) — Arc cannot
retrieve the log after the disconnect.

## 4. Delete the Azure resource

```bash
az connectedmachine delete --name "$MACHINE" --resource-group "$RG" --yes
```

Verify the machine is gone and the survivors are the ones you expect:

```bash
az connectedmachine list -g "$RG" --query "[].name" -o tsv
```

## 5. Let Terraform remove the relay resources

The machine's Hybrid Connection (`hc-<machine-name>` on the
`relay-manbrs-<env>` namespace) and its `Azure Relay Listener` role assignment
are managed by [`infrastructure/modules/arc-infra/relay.tf`](../../../infrastructure/modules/arc-infra/relay.tf),
which auto-discovers machines from the Arc resource group. The next
`terraform apply` for the environment will destroy them now that the
machine is gone.

## 6. Tidy the Manage side

In the Manage app, a `Relay` row may reference the machine via its
`hybrid_connection_name` (`hc-<machine-name>`). Check Django admin and delete
or disable it so nothing attempts to send worklist items to the dead
connection.

## Checklist (acceptance)

- [ ] Gateway services and installation directory (incl. data) removed from the machine
- [ ] Arc extensions deleted
- [ ] Machine disconnected from Arc, agent uninstalled
- [ ] Arc machine resource deleted from the resource group
- [ ] Hybrid Connection + role assignment removed by the next Terraform apply
- [ ] No enabled Manage `Relay` row pointing at the machine
- [ ] Trust informed the machine can be wiped / disposed of
