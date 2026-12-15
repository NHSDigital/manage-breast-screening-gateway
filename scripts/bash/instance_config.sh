#!/bin/bash
# Resolve per-instance settings from INSTANCE_NAME. Source this file; do not execute it.
#
# INSTANCE_NAME is empty for the standard install. A non-empty name (e.g. "pr-42")
# deploys an independent instance alongside it, with its own install folder,
# Windows services, firewall rules, scheduled tasks and DICOM/relay settings.
#
# Exports:
#   INSTANCE_NAME    Instance name ("" for the standard install)
#   INSTANCE_SUFFIX  "-<name>" appended to service, firewall rule and task names ("" for standard)
#   BASE_PATH        Install folder with forward slashes (written to .env)
#   BASE_PATH_WIN    Install folder with backslashes (passed to PowerShell)

INSTANCE_NAME="${INSTANCE_NAME:-}"

if [[ -n "$INSTANCE_NAME" && ! "$INSTANCE_NAME" =~ ^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$ ]]; then
    echo "ERROR: INSTANCE_NAME '${INSTANCE_NAME}' must be alphanumeric words separated by '-' (e.g. pr-42)" >&2
    return 1 2>/dev/null || exit 1
fi

INSTALL_ROOT="C:/Program Files/NHS/ManageBreastScreeningGateway"

if [[ -n "$INSTANCE_NAME" ]]; then
    INSTANCE_SUFFIX="-${INSTANCE_NAME}"
    BASE_PATH="${INSTALL_ROOT}/${INSTANCE_NAME}"
else
    INSTANCE_SUFFIX=""
    BASE_PATH="${INSTALL_ROOT}"
fi
BASE_PATH_WIN="${BASE_PATH//\//\\}"

export INSTANCE_NAME INSTANCE_SUFFIX BASE_PATH BASE_PATH_WIN
