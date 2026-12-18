#!/bin/bash
# Deploy the gateway app to all Arc machines matching a ring within an environment.
# Called by deploy_stage.sh.
#
# Usage: deploy_arc_ring.sh <environment> <ring> <release_tag>

set -euo pipefail

ENVIRONMENT=$1
RING=$2
RELEASE_TAG=$3

APP_SHORT_NAME="mbsgw"
ARC_RG="rg-${APP_SHORT_NAME}-${ENVIRONMENT}-uks-arc-enabled-servers"

RELAY_NAMESPACE_HOSTNAME="relay-manbrs-${ENVIRONMENT}.servicebus.windows.net"

# Per-instance settings (INSTANCE_NAME, e.g. "pr-42"): sets INSTANCE_SUFFIX, BASE_PATH
# (forward slashes — Python handles these fine on Windows and avoids .env escaping
# issues) and BASE_PATH_WIN. Empty INSTANCE_NAME is the standard install.
# shellcheck source=scripts/bash/instance_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/instance_config.sh"

# Optional per-instance overrides; the defaults are the standard install's values.
MWL_PORT="${MWL_PORT:-104}"
PACS_PORT="${PACS_PORT:-11112}"
PYTHON_VERSION=$(awk '/^python / {print $2}' .tool-versions)

echo "--- Ring: ${RING} | Environment: ${ENVIRONMENT} | Release: ${RELEASE_TAG} | Instance: ${INSTANCE_NAME:-default} ---"

# ── Per-environment config ─────────────────────────────────────────────────────
source "infrastructure/environments/${ENVIRONMENT}/variables.sh"
CLOUD_API_ENDPOINT="https://${CLOUD_API_HOSTNAME}/api/v1/dicom"

CLOUD_API_RESOURCE=$(az ad sp list \
    --display-name "spn-manbrs-web-api-${ENVIRONMENT}" \
    --query "[0].appId" -o tsv 2>/dev/null || echo "")
if [[ -z "$CLOUD_API_RESOURCE" ]]; then
    echo "##vso[task.logissue type=error]Could not resolve client ID for spn-manbrs-web-api-${ENVIRONMENT}"
    exit 1
fi

APPLICATIONINSIGHTS_CONNECTION_STRING=$(az monitor app-insights component show \
    --app "ai-${APP_SHORT_NAME}-${ENVIRONMENT}-arc-uks" \
    --resource-group "$ARC_RG" \
    --query connectionString -o tsv 2>/dev/null || echo "")
[[ -z "$APPLICATIONINSIGHTS_CONNECTION_STRING" ]] &&
    echo "##vso[task.logissue type=warning]Application Insights resource not found — telemetry will be disabled"

# ── Discover machines ──────────────────────────────────────────────────────────
MACHINES_JSON=$(az connectedmachine list \
    --resource-group "$ARC_RG" \
    --query "[?tags.DeploymentRing=='${RING}'].{name:name,location:location,allowedCallingAets:tags.AllowedCallingAets}" \
    --output json)

MACHINE_COUNT=$(echo "$MACHINES_JSON" | jq 'length')
if [[ "$MACHINE_COUNT" -eq 0 ]]; then
    echo "##vso[task.logissue type=warning]No machines found for ${RING} in ${ENVIRONMENT} — skipping"
    exit 0
fi

echo "Found ${MACHINE_COUNT} machine(s) for ${RING} in ${ENVIRONMENT}"

SUB_ID=$(az account show --query id -o tsv)
GITHUB_TOKEN="${GITHUB_TOKEN:-}"

# ── Submit all Run Commands, then wait in parallel ─────────────────────────────
# Arrays to track per-machine state
declare -a MACHINE_NAMES=()
declare -a RUN_CMD_NAMES=()

# Delete all submitted run commands on exit, whether the deploy succeeded or failed.
# Preserves the script's original exit code.
cleanup_run_commands() {
  local rc=$?
  set +e
  trap - EXIT
  local i machine name url
  for i in "${!RUN_CMD_NAMES[@]}"; do
    machine="${MACHINE_NAMES[$i]}"
    name="${RUN_CMD_NAMES[$i]}"
    url="https://management.azure.com/subscriptions/${SUB_ID}/resourceGroups/${ARC_RG}/providers/Microsoft.HybridCompute/machines/${machine}/runCommands/${name}?api-version=2024-07-10"
    state=$(az rest --method GET --url "${url}&\$expand=instanceView" \
      --query "properties.instanceView.executionState" -o tsv 2>/dev/null)

    if [[ "$state" == "Running" || "$state" == "Pending" ]]; then
      echo "##vso[task.logissue type=warning]Run command '${name}' on ${machine} is still ${state} — not deleting"
      continue
    fi

    echo "Deleting run command '${name}' on ${machine}..."
    if ! az rest --method DELETE --url "$url" --output none; then
      echo "##vso[task.logissue type=warning]Failed to delete run command '${name}' on ${machine}"
    fi
  done
  exit $rc
}
trap cleanup_run_commands EXIT


# API_ENVIRONMENT is used to set the AET and port for the MWL and PACS servers.
API_ENVIRONMENT=$(echo "$ENVIRONMENT" | tr '[:lower:]' '[:upper:]')
if [[ ${#API_ENVIRONMENT} -gt 4 ]]; then
    API_ENVIRONMENT=${API_ENVIRONMENT:0:3} # Truncate REVIEW and PREPROD to 3 chars to fit within AET length limit
fi

while IFS= read -r MACHINE_JSON; do
    MACHINE=$(echo "$MACHINE_JSON" | jq -r '.name')
    LOCATION=$(echo "$MACHINE_JSON" | jq -r '.location')
    ALLOWED_CALLING_AETS=$(echo "$MACHINE_JSON" | jq -r '.allowedCallingAets // empty')
    echo "Preparing deploy for $MACHINE ($LOCATION)..."

    # Named instances get their own hybrid connection (Terraform only manages the
    # standard hc-<machine> one), so a PR's relay listener never competes with the
    # standard instance for relay traffic. The machine identity needs the Listener role.
    if [[ -n "$INSTANCE_SUFFIX" ]]; then
        scripts/bash/provision_instance_relay.sh "$ENVIRONMENT" "$ARC_RG" "$MACHINE" "$INSTANCE_SUFFIX"
    fi

    # Build .env, then base64-encode to pass newlines as a run command parameter.
    # NOTE: Arc Run Command drops protectedParameters for inline source.script,
    # so EnvContentB64 travels as a regular parameter (base64-encoded, not plain text).
    ENV_CONTENT="AZURE_RELAY_NAMESPACE=${RELAY_NAMESPACE_HOSTNAME}
AZURE_RELAY_HYBRID_CONNECTION=hc-${MACHINE}${INSTANCE_SUFFIX}
CLOUD_API_ENDPOINT=${CLOUD_API_ENDPOINT}
CLOUD_API_RESOURCE=${CLOUD_API_RESOURCE}
APPLICATIONINSIGHTS_CONNECTION_STRING=${APPLICATIONINSIGHTS_CONNECTION_STRING}
ENVIRONMENT=${ENVIRONMENT}
INSTANCE_SUFFIX=${INSTANCE_SUFFIX}
MWL_AET=${MWL_AET:-RUBIE_MWL_${API_ENVIRONMENT}}
MWL_PORT=${MWL_PORT}
MWL_DB_PATH=${BASE_PATH}/data/worklist.db
PACS_AET=${PACS_AET:-RUBIE_PACS_${API_ENVIRONMENT}}
PACS_PORT=${PACS_PORT}
PACS_STORAGE_PATH=${BASE_PATH}/data/storage
PACS_DB_PATH=${BASE_PATH}/data/pacs.db
LOG_LEVEL=INFO
SAMPLE_IMAGES_PATH=${BASE_PATH}/current/sample_images"

    # Per-machine DICOM access control from the machine's AllowedCallingAets Arc
    # tag (comma-separated). No tag means the lines are omitted and the DICOM
    # servers accept any calling AE title — see ADR-009. SMOKE_TEST_AET (the
    # calling title for all internally generated test traffic) is always
    # appended.
    if [[ -n "$ALLOWED_CALLING_AETS" ]]; then
        ENV_CONTENT="${ENV_CONTENT}
PACS_ALLOWED_CALLING_AETS=${ALLOWED_CALLING_AETS},SMOKE_TEST_AET
MWL_ALLOWED_CALLING_AETS=${ALLOWED_CALLING_AETS},SMOKE_TEST_AET"
        echo "Restricting DICOM calling AE titles for $MACHINE to: $ALLOWED_CALLING_AETS (+ SMOKE_TEST_AET)"
    fi

    # Cross-platform base64 encoding (works on macOS and Linux)
    ENV_CONTENT_B64=$(printf '%s' "$ENV_CONTENT" | base64 | tr -d '\n')

    # deploy.ps1 is embedded directly in source.script (limit ~4 MB) rather than passed
    # as a parameter value. Parameter values are passed on the PowerShell command line and
    # the Windows command line limit (32,767 chars) would be exceeded by the ~40 KB script.

    # Stable per release+machine: re-deploying the same release re-uses the name and
    # Azure returns the previous execution's result — see the onboarding runbook.
    CLEAN_TAG=$(echo "${RELEASE_TAG}" | tr '.' '-' | tr '/' '-')
    RUN_CMD_NAME="deploy-mbsgw-${CLEAN_TAG}${INSTANCE_SUFFIX}-${MACHINE}"

    CMD_URL="https://management.azure.com/subscriptions/${SUB_ID}/resourceGroups/${ARC_RG}/providers/Microsoft.HybridCompute/machines/${MACHINE}/runCommands/${RUN_CMD_NAME}?api-version=2024-07-10"

    BODY=$(jq -n \
        --arg loc "$LOCATION" \
        --rawfile script scripts/powershell/deploy.ps1 \
        --arg tag "$RELEASE_TAG" \
        --arg pyver "$PYTHON_VERSION" \
        --arg envb64 "$ENV_CONTENT_B64" \
        --arg token "$GITHUB_TOKEN" \
        --arg env "$ENVIRONMENT" \
        --arg suffix "$INSTANCE_SUFFIX" \
        --arg basepath "$BASE_PATH_WIN" \
        '{
      location: $loc,
      properties: {
        source: { script: $script },
        parameters: ([
          { name: "ReleaseTag",    value: $tag   },
          { name: "PythonVersion", value: $pyver },
          { name: "EnvContentB64", value: $envb64 },
          { name: "GitHubToken",   value: $token },
          { name: "Environment",   value: $env }
        ] + (if $suffix == "" then [] else [
          { name: "InstanceSuffix",  value: $suffix   },
          { name: "BaseInstallPath", value: $basepath }
        ] end)),
        runAsSystem:      true,
        timeoutInSeconds: 1800
      }
    }')

    echo "Submitting run command '$RUN_CMD_NAME' for $MACHINE..."
    PUT_RESPONSE=$(az rest --method PUT \
        --url "$CMD_URL" \
        --body "$BODY" \
        --output json)

    PROV_STATE=$(echo "$PUT_RESPONSE" | jq -r '.properties.provisioningState // "unknown"')
    echo "Run command submitted for $MACHINE: $PROV_STATE"

    MACHINE_NAMES+=("$MACHINE")
    RUN_CMD_NAMES+=("$RUN_CMD_NAME")

done < <(echo "$MACHINES_JSON" | jq -c '.[]')

# ── Wait for all machines in parallel ─────────────────────────────────────────
echo "Waiting for ${#MACHINE_NAMES[@]} machine(s) in parallel..."

declare -a PIDS=()
for i in "${!MACHINE_NAMES[@]}"; do
    MACHINE="${MACHINE_NAMES[$i]}"
    RUN_CMD_NAME="${RUN_CMD_NAMES[$i]}"
    (
        scripts/bash/wait_arc_run_command.sh "$MACHINE" "$ARC_RG" "$RUN_CMD_NAME" &&
            echo "Deploy succeeded for $MACHINE" ||
            {
                echo "ERROR: Deploy failed for $MACHINE"
                exit 1
            }
    ) &
    PIDS+=($!)
done

FAILED=0
for i in "${!PIDS[@]}"; do
    if ! wait "${PIDS[$i]}"; then
        FAILED=1
    fi
done

exit $FAILED
