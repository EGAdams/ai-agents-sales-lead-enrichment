# ADW demos in n8n

Pull this repository on each machine that needs the latest workflow exports, adapter, or Codex skill. Open this repository in Codex to use the project skill `$adw-to-n8n`.

- Import `adw-hello-world.json` for the standalone manual demo.
- Import `adw-receipt-address.json` for the manual receipt demo. Its HTTP nodes call a Python adapter on the same host as n8n.

## Set up the receipt adapter

Run these commands on the n8n host. They assume this repository is at `~/ai-agents-sales-lead-enrichment` and the existing ADW checkout is at `~/agent_blocks`. If your checkouts live elsewhere, update the paths on the unit's `ExecStart` line to match.

```bash
python3 -m venv ~/.local/share/lead-enrichment-n8n/adw-venv
~/.local/share/lead-enrichment-n8n/adw-venv/bin/python -m pip install 'pydantic>=2,<3'
mkdir -p ~/.config/systemd/user
cp ~/ai-agents-sales-lead-enrichment/n8n/adw-receipt-address.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now adw-receipt-address.service
```

Run the workflow manually with the included sample OCR text. View adapter logs with `journalctl --user -u adw-receipt-address.service`.

After pulling changes, restart the adapter service to load Python updates. If the service unit changed, copy it again and reload systemd before restarting. Apply changes from the workflow exports to the corresponding workflows in the n8n editor. Git updates the files on disk, while n8n stores its workflows in its database.
