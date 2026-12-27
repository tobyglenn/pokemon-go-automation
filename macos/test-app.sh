#!/bin/bash
# Offline tests. No production settings, phones, app processes or network endpoints.
set -euo pipefail
cd "$(dirname "$0")/.."
scratch="$(mktemp -d "${TMPDIR:-/tmp}/pogo-app-test.XXXXXXXX")"
trap 'rm -rf "$scratch"' EXIT
ulimit -c 0
mkdir -p "$scratch"/{config,state,tmp}
export TMPDIR="$scratch/tmp" POGO_CONFIG_DIR="$scratch/config" POGO_STATE_DIR="$scratch/state"
export POGO_AI_BACKEND=off
flags=(-swift-version 5 -parse-as-library -target "$(uname -m)-apple-macosx14.0" -warnings-as-errors)
xcrun swiftc "${flags[@]}" -typecheck macos/*.swift
test_group() {
    local suite="$1"
    shift
    xcrun swiftc "${flags[@]}" "$@" "macos/tests/$suite.swift" -o "$scratch/$suite"
    "$scratch/$suite"
}
service=(macos/{PoGOFleetModels,FleetBridgeService}.swift)
model=("${service[@]}" macos/{CommandArguments,FleetPolling,PoGOFleetModel}.swift)
test_group FleetBridgeServiceTests "${service[@]}"
test_group PoGOFleetModelTests "${model[@]}"
test_group LogConsoleViewTests macos/{LogConsoleView,PoGOTheme}.swift
test_group WorkflowPagesTests "${model[@]}" macos/{WorkflowPages,PoGOTheme}.swift
