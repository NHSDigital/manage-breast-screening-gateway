#!/bin/bash
# Remove a named gateway instance (e.g. pr-42) from every Arc machine in a ring and
# delete its relay hybrid connections.
#
# Usage: teardown_instance.sh <environment> <ring> <instance-name>
# Env:   ARM_* credentials (set by the AzureCLI@2 task)

set -euo pipefail

ENVIRONMENT=$1
RING=$2
INSTANCE_NAME=$3

if [[ -z "$INSTANCE_NAME" ]]; then
    echo "ERROR: INSTANCE_NAME is required; refusing to tear down the standard install" >&2
    exit 1
fi

# shellcheck source=scripts/bash/instance_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/instance_config.sh"

ARC_RG="rg-mbsgw-${ENVIRONMENT}-uks-arc-enabled-servers"
RELAY_RG="rg-manbrs-${ENVIRONMENT}-uks"
RELAY_NAMESPACE="relay-manbrs-${ENVIRONMENT}"
SUB_ID=$(az account show --query id -o tsv)

MACHINES_JSON=$(az connectedmachine list \
    --resource-group "$ARC_RG" \
    --query "[?tags.DeploymentRing=='${RING}'].{name:name,location:location}" \
    --output json)

if [[ "$(echo "$MACHINES_JSON" | jq 'length')" -eq 0 ]]; then
    echo "No machines found for ${RING} in ${ENVIRONMENT} — nothing to tear down"
    exit 0
fi

FAILED=0
while IFS= read -r MACHINE_JSON; do
    MACHINE=$(echo "$MACHINE_JSON" | jq -r '.name')
    LOCATION=$(echo "$MACHINE_JSON" | jq -r '.location')
    RUN_CMD_NAME="remove-mbsgw${INSTANCE_SUFFIX}-${MACHINE}"
    URL="https://management.azure.com/subscriptions/${SUB_ID}/resourceGroups/${ARC_RG}/providers/Microsoft.HybridCompute/machines/${MACHINE}/runCommands/${RUN_CMD_NAME}?api-version=2024-07-10"

    BODY=$(jq -n \
        --arg loc "$LOCATION" \
        --rawfile script scripts/powershell/remove_instance.ps1 \
        --arg suffix "$INSTANCE_SUFFIX" \
        --arg basepath "$BASE_PATH_WIN" \
        '{
      location: $loc,
      properties: {
        source: { script: $script },
        parameters: [
          { name: "InstanceSuffix",  value: $suffix   },
          { name: "BaseInstallPath", value: $basepath }
        ],
        runAsSystem:      true,
        timeoutInSeconds: 600
      }
    }')

    echo "Removing instance ${INSTANCE_NAME} from ${MACHINE}..."
    az rest --method PUT --url "$URL" --body "$BODY" --output none
    if scripts/bash/wait_arc_run_command.sh "$MACHINE" "$ARC_RG" "$RUN_CMD_NAME"; then
        echo "Removed ${INSTANCE_NAME} from ${MACHINE}"
    else
        echo "##vso[task.logissue type=error]Failed to remove ${INSTANCE_NAME} from ${MACHINE}"
        FAILED=1
    fi
    az rest --method DELETE --url "$URL" --output none ||
        echo "##vso[task.logissue type=warning]Failed to delete run command ${RUN_CMD_NAME}"

    # Only drop the hybrid connection once the listener on the VM is gone.
    if [[ "$FAILED" -eq 0 ]]; then
        az relay hyco delete \
            --resource-group "$RELAY_RG" \
            --namespace-name "$RELAY_NAMESPACE" \
            --name "hc-${MACHINE}${INSTANCE_SUFFIX}" 2>/dev/null || true
    fi
done < <(echo "$MACHINES_JSON" | jq -c '.[]')

exit $FAILED
