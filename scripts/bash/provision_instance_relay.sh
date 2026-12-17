#!/bin/bash
# Create (idempotently) the relay hybrid connection for a named gateway instance on
# one Arc machine, and grant the machine's managed identity the Azure Relay Listener
# role on it. The standard hc-<machine> connection is managed by Terraform; instances
# such as pr-42 are short-lived and managed here instead.
#
# Usage: provision_instance_relay.sh <environment> <arc-resource-group> <machine> <instance-suffix>
# Requires an identity that can create relay hybrid connections and role assignments.

set -euo pipefail

ENVIRONMENT=$1
ARC_RG=$2
MACHINE=$3
INSTANCE_SUFFIX=$4

RELAY_RG="rg-manbrs-${ENVIRONMENT}-uks"
RELAY_NAMESPACE="relay-manbrs-${ENVIRONMENT}"
HC_NAME="hc-${MACHINE}${INSTANCE_SUFFIX}"

echo "Ensuring hybrid connection ${HC_NAME} exists..."
HC_ID=$(az relay hyco create \
    --resource-group "$RELAY_RG" \
    --namespace-name "$RELAY_NAMESPACE" \
    --name "$HC_NAME" \
    --requires-client-authorization true \
    --query id -o tsv)

PRINCIPAL_ID=$(az connectedmachine show \
    --resource-group "$ARC_RG" \
    --name "$MACHINE" \
    --query identity.principalId -o tsv)
if [[ -z "$PRINCIPAL_ID" ]]; then
    echo "##vso[task.logissue type=error]No managed identity found for ${MACHINE}"
    exit 1
fi

echo "Granting Azure Relay Listener on ${HC_NAME} to ${MACHINE}..."
# Re-running for an existing assignment is a no-op, so only fail on a real error.
EXISTING=$(az role assignment list \
    --assignee "$PRINCIPAL_ID" \
    --role "Azure Relay Listener" \
    --scope "$HC_ID" \
    --query "length(@)" -o tsv)
if [[ "$EXISTING" == "0" ]]; then
    az role assignment create \
        --assignee-object-id "$PRINCIPAL_ID" \
        --assignee-principal-type ServicePrincipal \
        --role "Azure Relay Listener" \
        --scope "$HC_ID" \
        --output none
fi
