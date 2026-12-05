#!/usr/bin/env bash
# Register the connector hub as a user-scoped MCP server with the Claude Code CLI.
# Other MCP clients: point them at the command printed by `--dry-run`.
#
#   scripts/install.sh            install dependencies and register
#   scripts/install.sh --dry-run  only print what would be run
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="connectors"

UV="$(command -v uv || true)"
if [[ -z "$UV" ]]; then
  echo "uv is required: https://docs.astral.sh/uv/" >&2
  exit 1
fi

# The venv entry point, by absolute path: MCP clients often start servers with a minimal PATH.
SERVER=("$REPO/.venv/bin/connectors" serve)

if [[ "${1:-}" == "--dry-run" ]]; then
  echo "Would run:"
  echo "  $UV sync --project $REPO"
  echo "  claude mcp add --scope user $NAME -- ${SERVER[*]}"
  exit 0
fi

if ! command -v claude >/dev/null; then
  echo "The 'claude' CLI was not found. Register this command with your MCP client instead:" >&2
  echo "  ${SERVER[*]}" >&2
  exit 1
fi

"$UV" sync --project "$REPO"
claude mcp add --scope user "$NAME" -- "${SERVER[@]}"

echo
echo "Registered '$NAME'. Next:"
echo "  $REPO/.venv/bin/connectors scan"
echo "  $REPO/.venv/bin/connectors approve <id> --name <friendly name>"
