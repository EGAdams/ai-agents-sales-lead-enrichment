#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
app_dir="$HOME/.local/share/n8n"
venv_dir="$HOME/.local/share/lead-enrichment-n8n/adw-venv"
adw_dir="$HOME/agent_blocks"
unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
unit=adw-receipt-address.service
n8n_version=2.50.8

if [[ "$repo_dir" != "$HOME/ai-agents-sales-lead-enrichment" ]]; then
    printf 'Run this script from the checkout at %s. The adapter service uses that path.\n' \
        "$HOME/ai-agents-sales-lead-enrichment" >&2
    exit 1
fi

if ! command -v node >/dev/null || ! command -v npm >/dev/null ||
    ! node -e 'process.exit(Number(process.versions.node.split(".")[0]) < 24 ? 1 : 0)'; then
    printf 'Load Node.js 24 and npm in this terminal, then rerun this script.\n' >&2
    exit 1
fi

if ! systemctl --user show-environment >/dev/null; then
    printf 'Run this in a logged-in Rosemary46 terminal so the user service manager is available.\n' >&2
    exit 1
fi

mkdir -p "$app_dir"
cd "$app_dir"
if ! node -e 'require("sqlite3"); process.exit(require("n8n/package.json").version === process.argv[1] ? 0 : 1)' "$n8n_version" 2>/dev/null; then
    printf 'Installing n8n and its SQLite driver…\n'
    if [[ ! -f package.json ]]; then
        npm init --yes >/dev/null
    fi
    npm pkg set 'allowScripts.sqlite3=true' --json
    npm install --ignore-scripts=false --foreground-scripts \
        "n8n@$n8n_version" sqlite3@5.1.7
    node -e 'require("sqlite3"); console.log("SQLite driver loaded")'
fi

if [[ ! -e "$adw_dir" ]]; then
    git clone git@github.com:EGAdams/agent_blocks.git "$adw_dir"
fi
if [[ ! -f "$adw_dir/adws/adw_modules/receipt_address.py" ]]; then
    printf 'Receipt ADW code is missing from %s/adws/adw_modules.\n' "$adw_dir" >&2
    exit 1
fi

printf 'Setting up the receipt adapter…\n'
if [[ ! -x "$venv_dir/bin/python" ]]; then
    if ! python3 -m venv "$venv_dir"; then
        printf 'On Ubuntu, install python3-venv and rerun this script.\n' >&2
        exit 1
    fi
fi
"$venv_dir/bin/python" -m pip install 'pydantic>=2,<3'
install -D -m 644 "$repo_dir/n8n/$unit" "$unit_dir/$unit"
systemctl --user daemon-reload
systemctl --user enable "$unit"
systemctl --user restart "$unit"

if ! curl --fail --silent --show-error --retry 5 --retry-connrefused --retry-delay 1 \
    --max-time 2 --header 'Content-Type: application/json' --data '{"text":"Test receipt"}' \
    http://127.0.0.1:5681/extract-address >/dev/null; then
    journalctl --user -u "$unit" -n 20 --no-pager >&2
    exit 1
fi

printf 'Open http://127.0.0.1:5678/ on this machine when n8n is ready.\n'
printf 'For first-time setup, import these files in the editor:\n  %s\n  %s\n' \
    "$repo_dir/n8n/adw-hello-world.json" "$repo_dir/n8n/adw-receipt-address.json"
N8N_LISTEN_ADDRESS=127.0.0.1 exec "$app_dir/node_modules/.bin/n8n" start
