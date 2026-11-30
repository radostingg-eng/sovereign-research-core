#!/bin/bash
set -euo pipefail
export AZURE_CONFIG_DIR="${SOVEREIGN_AZURE_CONFIG_DIR:-$HOME/.azure-sovereign}"
export SOVEREIGN_AZURE_CONFIG_DIR="$AZURE_CONFIG_DIR"

repo="${1:?profile repository path is required}"
worker_id="${2:?worker id is required}"
python_bin="${PYTHON_BIN:-python3}"
state_root="${SOVEREIGN_WORKER_STATE_ROOT:-$HOME/.local/state/sovereign-research-workers}"
outbox="$state_root/$worker_id/outbox"
lead_priority="${SOVEREIGN_AZURE_LEAD_PRIORITY:-normal}"

case "$lead_priority" in
  primary|normal)
    ;;
  *)
    echo "SOVEREIGN_AZURE_LEAD_PRIORITY must be primary or normal" >&2
    exit 64
    ;;
esac

"$python_bin" "$repo/ops/azure_worker.py" \
  --feedback "$repo/host_input/FEEDBACK.json" \
  --outbox-dir "$outbox" \
  --worker-id "$worker_id" \
  --endpoint "${SOVEREIGN_AZURE_ENDPOINT:?azure endpoint is required}" \
  --deployment "${SOVEREIGN_AZURE_DEPLOYMENT:?deployment is required}" \
  --subscription "${SOVEREIGN_AZURE_SUBSCRIPTION:?subscription is required}" \
  --token-scope "${SOVEREIGN_AZURE_TOKEN_SCOPE:-https://ai.azure.com/.default}" \
  --auth-mode "${SOVEREIGN_AZURE_AUTH_MODE:?azure auth mode is required}" \
  --resource-group "${SOVEREIGN_AZURE_RESOURCE_GROUP:-}" \
  --account-name "${SOVEREIGN_AZURE_ACCOUNT_NAME:-}" \
  --key-vault-name "${SOVEREIGN_AZURE_KEY_VAULT_NAME:-}" \
  --key-secret-name "${SOVEREIGN_AZURE_KEY_SECRET_NAME:-}" \
  --key-vault-subscription "${SOVEREIGN_AZURE_KEY_VAULT_SUBSCRIPTION:-}" \
  --max-output-tokens "${SOVEREIGN_AZURE_MAX_OUTPUT_TOKENS:-8000}" \
  --target-offset "${SOVEREIGN_AZURE_TARGET_OFFSET:-0}" \
  --role "${SOVEREIGN_AZURE_ROLE:-primary_frame}" \
  --reasoning-effort "${SOVEREIGN_AZURE_REASONING_EFFORT:-low}" \
  --lead-priority "$lead_priority"

"$python_bin" "$repo/ops/publish_research_inbox.py" \
  --profile-root "$repo" \
  --outbox-dir "$outbox"
