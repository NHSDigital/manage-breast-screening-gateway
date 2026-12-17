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
#   MWL_PORT, PACS_PORT, MWL_AET, PACS_AET  Derived for pr-<number> instances only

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

# PR instances (pr-<number>) get a unique port pair and AE titles derived from the PR
# number, so they never collide with each other or with the standard install
# (104 / 11112). Explicit MWL_PORT / PACS_PORT / MWL_AET / PACS_AET values win.
# 20000 + 2n stays below 65535 for PR numbers up to 22767. AE titles are max 16 chars.
if [[ "$INSTANCE_NAME" =~ ^pr-([0-9]+)$ ]]; then
    PR_NUMBER="${BASH_REMATCH[1]}"
    if ((PR_NUMBER > 22000)); then
        echo "ERROR: PR number ${PR_NUMBER} is too large to derive a unique DICOM port" >&2
        return 1 2>/dev/null || exit 1
    fi
    MWL_PORT="${MWL_PORT:-$((20000 + PR_NUMBER * 2))}"
    PACS_PORT="${PACS_PORT:-$((20001 + PR_NUMBER * 2))}"
    MWL_AET="${MWL_AET:-MWL_PR${PR_NUMBER}}"
    PACS_AET="${PACS_AET:-PACS_PR${PR_NUMBER}}"
    export MWL_PORT PACS_PORT MWL_AET PACS_AET
fi

export INSTANCE_NAME INSTANCE_SUFFIX BASE_PATH BASE_PATH_WIN
