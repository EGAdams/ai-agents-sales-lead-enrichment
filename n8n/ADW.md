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

## Cashy Bank of America login (BATI)

`cashy-bofa-login.json` runs Cashy's sign-in steps for Bank of America. Its HTTP nodes call `adw_cashy_login.py` on `127.0.0.1:5682`, which runs Cashy's own ADWs (`adw_cashy_open_bank.py`, `adw_cashy_click_login.py`, `adw_cashy_logged_in.py`, and `adw_r46_chrome_allow.py` for the Allow box) from `~/agent_blocks/adws`. Each step keeps its ADW id and run record. n8n, the adapter, and the Chrome that Cashy drives must all be on the same machine.

| Node | What happens |
| --- | --- |
| `chrome` | Checks that Cashy can reach Chrome through the relay. If Chrome's **Allow remote debugging?** box is up, it waits up to 30 seconds for someone to click it, then answers `needs_allow`. |
| `Chrome Ready?` | `connected` goes to `open_bank`, `needs_allow` goes to **Allow Chrome?**, and anything else (relay down, Chrome not open) goes to **Login Failed** with the reason. |
| `Allow Chrome?` | A form asks the person: **Yes, press Allow for me**, **I clicked Allow myself** (checks again), or **Stop for now**. The wait ends after 10 minutes. |
| `allow_chrome` | The person's yes is the approval: Cashy presses Allow in that one box (`adw_r46_chrome_allow.py`, with the words recorded), then waits for the relay to connect. It presses nothing when more than one box, or none, is showing. |
| `Chrome Allowed?` | Connected goes to `open_bank`; anything else goes to **Login Failed** with Cashy's message. |
| `open_bank` | Opens the Bank of America sign-in page. Cashy presses Log In only when Chrome's password manager has already filled the form. |
| `After open_bank` | `ready` goes to **Signed In**, `awaiting_user_login` with `ok` true goes to `click_login`, and anything else goes to **Login Failed**. A failed step (`ok` false) never reaches the person's form, whatever its `state` says. |
| `click_login` | Presses Log In again, or hands the sign-in to the person. `After click_login` also needs `ok` true before `wait_signed_in`. |
| `wait_signed_in` | The person finishes signing in in Chrome, including any code or phone check; nobody submits a form. Cashy listens to the bank tab's own page events over the DevTools websocket (through the relay) and reads the page the moment it changes, again a second later, and every 5 seconds when it is quiet. She answers `signed_in` only when the page shows a sign-out link; a password field or an unreadable page keeps her listening. If the tab closes she follows the bank tab still open. The wait ends after 10 minutes with `timed_out`. |
| `Signed In Seen?` | `ok` true and `signed_in` goes to `logged_in`; `timed_out` or a failure goes to **Login Not Finished**. |
| `logged_in` | Cashy checks the page again with her own ADW and records the sign-in. |

Nobody types, reads, or stores a password or code. The adapter fixes the bank to Bank of America and sends `--actor n8n`, so nothing from n8n can approve a payment or transfer. Cashy drops private page values except the `sign_in` status word.

### Setup on BATI

Cashy drives BATI's everyday Chrome (Windows user `NewUser`) through the relay on `127.0.0.1:9223`, the same way she does on R46. She never starts a separate debug Chrome. BATI runs Windows 10, which can't use R46's mirrored WSL networking, so the relay reaches Chrome through a Windows Python pipe (`~/agent_blocks/adws/chrome_relay/windows_loopback.py`). No Windows port, firewall, or networking setting changes.

1. In BATI's everyday Chrome, open `chrome://inspect/#remote-debugging` and turn remote debugging on. This is needed once.
2. The first time Cashy connects after each Chrome start, Chrome shows an **Allow** box. Click it, or choose **Yes, press Allow for me** in the workflow's **Allow Chrome?** form and Cashy presses it.
3. These user units run on BATI:

| Unit | Source | Port |
| --- | --- | --- |
| `everyday-chrome-relay.service` | `~/agent_blocks/agent_bridge/systemd/everyday-chrome-relay-bati.service` | 9223 |
| `adw-cashy-login.service` | `n8n/adw-cashy-login.service` | 5682 |
| `adw-n8n.service` | `n8n/adw-n8n.service` (Node 26 from nvm) | 5678 |

To install or update a unit:

```bash
cp ~/ai-agents-sales-lead-enrichment/n8n/adw-cashy-login.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now adw-cashy-login.service
```

`curl -s 127.0.0.1:9223/json/version` shows `"Relay-Connected"`. `curl -s -X POST 127.0.0.1:5682/chrome -d '{"session":"bati-bofa"}'` asks the adapter the same question the workflow's `chrome` node asks. The adapter's tests run with `python3 -m unittest discover -s n8n/tests`. View logs with `journalctl --user -u <unit> -n 50 --no-pager`. On R46, the adapter uses the same port, 9223.
