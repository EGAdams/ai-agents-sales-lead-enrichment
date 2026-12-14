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

`curl -s 127.0.0.1:9223/json/version` shows `"Relay-Connected"`. `curl -s -X POST 127.0.0.1:5682/chrome -d '{"session":"bati-bofa"}'` asks the adapter the same question the workflow's `chrome` node asks. The adapter's tests run with `~/agent_blocks/lancedb_memory/.venv/bin/python -m unittest discover -s n8n/tests` (the adapter validates its request bodies with pydantic, which the system Python lacks). View logs with `journalctl --user -u <unit> -n 50 --no-pager`. On R46, the adapter uses the same port, 9223.

## Canvas mouse controls (standard for every workflow)

Every workflow opened in this n8n gets the same canvas controls: scroll the wheel to zoom around the pointer, left-drag empty canvas to pan (middle-drag also pans), and Shift-drag to box-select. The zoom in, zoom out and fit buttons at the bottom left work as usual. These are a property of the editor, not of a workflow, so a new workflow needs nothing in its JSON. Do not add a per-workflow setting; the login and statement workflows both get them this way.

The controls come from `~/agent_blocks/adws/n8n_bridge/patch_canvas_mouse.py`, run before every n8n start by the drop-in `~/.config/systemd/user/adw-n8n.service.d/canvas-mouse.conf` (source: `~/agent_blocks/adws/n8n_bridge/systemd/adw-n8n.service.d/`). It is pinned to editor 2.50.6 and refuses any other version, so an n8n upgrade needs the patch checked against the new bundle.

Check it on a machine:

```bash
systemctl --user cat adw-n8n | grep canvas-mouse
curl -s http://127.0.0.1:5678/assets/useWorkflowDocumentRenderData-430mROWD.js | grep -c 'pan-on-scroll":!1'   # 1 = on
```

On a new machine, copy the drop-in, then `systemctl --user daemon-reload && systemctl --user restart adw-n8n`, and hard-refresh open editor tabs (Ctrl+Shift+R). The Form Trigger page that opens for "Pick Month" is an ordinary web page, not a canvas, so browser zoom (Ctrl + wheel) applies there.

## Object Debugger (standard for every workflow)

Every workflow must show up in the shared Object Debugger
(`https://desktop-2obsqmc.tailb8fc54.ts.net:8790/object-debugger.html`). Nothing in the workflow JSON does this.
SQMC's `n8n-object-trace@BATI` unit reads BATI's n8n over SSH and mirrors node names, statuses, timings and ADW ids
(never payloads) into the debugger. It only mirrors workflows it is told about, so a new workflow needs two edits:

1. Add its id and title to `ALLOWED` in `agent_blocks/lancedb_memory/object_trace/adapters/n8n_history.py`
   (on BATI and on SQMC). A new result word a node returns goes in `OUTCOMES` there too.
2. On SQMC, add the id to `N8N_TRACE_ARGUMENTS` in `~/.config/n8n-object-trace/BATI.env`, then
   `systemctl --user restart n8n-object-trace@BATI`.

Check: `curl -s "http://127.0.0.1:8790/api/adw-sequence?run=n8n:bati:<execution id>"` on SQMC lists the run.

## Cashy Bank of America statement (BATI)

`cashy-bofa-statement.json` (workflow id `CsBofaStmtBATI01`) downloads one month's statement PDF after the login workflow has signed in. It uses the same adapter and the same session (`bati-bofa`), so run **Cashy Bank of America Login (BATI)** first, then this. It is inactive and started by hand, like the login workflow. Its steps run `adw_cashy_get_statement.py` and `adw_cashy_click_number.py` from `~/agent_blocks/adws`, so each keeps its ADW id and run record.

**To run it:** open the workflow and click **Execute workflow**. A form opens in a new tab with a **Month** dropdown (the last 24 months, newest first, moving with today's date); pick one and submit.

| Node | What happens |
| --- | --- |
| `Pick Month` | An n8n Form Trigger with the Month dropdown. |
| `Statement Request` | The selected month and the signed-in session. This workflow requests Adv Plus Banking ending in 1729. |
| `still_signed_in` | Cashy reads the bank tab once with her page reader. A sign-out link is `signed_in`; a sign-in form is `signed_out`; anything else, such as the post-login offers page, is `unclear`. Banks sign people out when idle. |
| `Still Signed In?` | Only `signed_out` (or Chrome not readable) goes to **Sign In First**. `unclear` goes on, because a signed-in session can sit on a page with no sign-out link. |
| `get_statement` | Cashy opens the account from the overview, opens Statements & Documents, and verifies the account and statement date on the download card. She checks the PDF and saves it under Windows `Downloads\BrowserRecorder`. |
| `After get_statement` | `downloaded` (task `completed`) goes to **Statement Downloaded**, which carries `file`, `path` and Cashy's message. `needs a choice` (several links match the month) goes to **Which Statement?**. `sign in again` goes to **Sign In First**. Anything else goes to **Statement Failed** with Cashy's message. |
| `Which Statement?` | A form lists the matching links; give the number of the right one. Gives up after 10 minutes (**Statement Not Finished**). |
| `choose_statement` | Cashy presses that option and finishes the download. The answer goes back through `After get_statement`. |

The adapter sends `--actor n8n` and fixes the bank, so nothing from n8n can approve a payment or transfer. A request body that names anything but `session`, `period`, `account` and `again` (or `number` for the choice) is refused with a 400 before any ADW runs.

If Cashy cannot verify a statement for the selected account and month, **Statement Failed** shows the reason.
