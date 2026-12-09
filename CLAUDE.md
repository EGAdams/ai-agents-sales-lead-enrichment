# Sales Lead Enrichment and ADW demos

## Repository map

- `code/01_test_oxylabs_search.py` and `code/02_test_oxylabs_scrape.py` demonstrate Oxylabs Search and Scrape. `code/03_lead_enrichment_agent.py` runs the Python enrichment loop.
- `n8n/sales-lead-enrichment-agent.json` is the sales workflow. Use `code/sample-leads.csv` for a demo Google Sheet and `code/prompts.md` for prompts, output schema, and field mappings.
- `README.md` has the sales setup. `slides-and-diagrams.md` explains the architecture. `n8n/ADW.md` covers the ADW demos and receipt adapter.

## Rosemary46 setup

Open the repository at `~/ai-agents-sales-lead-enrichment` in the Linux environment. The n8n editor runs at `http://127.0.0.1:5678/` on Rosemary46. The first browser visit may prompt for a local owner account.

Both manual demos were imported into the personal project on Rosemary46. Check the existing workflows before importing another copy.

| Demo | Workflow export | Rosemary46 editor path | Sample result |
| --- | --- | --- | --- |
| ADW Hello World | `n8n/adw-hello-world.json` | `/workflow/muoFnNB0BErji1tM` | `Hello World` |
| ADW Receipt Address | `n8n/adw-receipt-address.json` | `/workflow/ZC4wllba0AjY4LAY` | `address_found` |

- Check the runtime with `curl -fsS http://127.0.0.1:5678/healthz/readiness`. The initial background launch used the user unit `adw-n8n.service`. Check its logs with `journalctl --user -u adw-n8n -n 50 --no-pager`.
- If n8n is down, run `./n8n/setup-adw.sh` from the checkout with Node.js 24 and npm on the path. The script starts n8n in the foreground. Rosemary46 already has n8n 2.50.8 and a working SQLite driver under `~/.local/share/n8n`. Its original npm install was killed for lack of memory, so check the existing install before trying to reinstall. Preserve the SQLite database and encryption configuration in `~/.n8n`.
- The Python receipt adapter runs as `adw-receipt-address.service` and listens at `127.0.0.1:5681`. Use `systemctl --user status adw-receipt-address` and `journalctl --user -u adw-receipt-address -n 50 --no-pager` to troubleshoot it. Restart the service after changing the adapter or the underlying Python code.

## Working on ADW ports

Read `.agents/skills/adw-to-n8n/SKILL.md` as the porting checklist. Map meaningful ADW phases to named n8n nodes and pass phase outputs as JSON so each step is inspectable. Use native n8n branches for conditions and reuse existing Python functions for substantive ADW logic.

The receipt demo calls `POST /extract-address` and `POST /finalize` on the adapter in `n8n/adw_receipt_address.py`. The adapter imports the original phases from `~/agent_blocks/adws/adw_modules/receipt_address.py`. For receipt changes, run the sample OCR fixture, then add a second street-address line and verify the review branch. Confirm the target n8n instance and preserve existing workflow IDs when updating imported workflows. Git pulls update the exports on disk, while the editor runs the copies stored in n8n's database.

## Coding and checks

- Use four-space indentation, `snake_case`, and the existing Python type hints. Keep the standalone Oxylabs checks standard-library-only.
- When changing enrichment output fields, update the Python schema, `code/prompts.md`, and the n8n field mappings together. Verify the sales workflow against one demo sheet row.
- The sales examples use `OXYLABS_KEY` and `OPENAI_API_KEY` as described in `README.md`. Keep credentials, local databases, and encryption keys out of Git and workflow exports. Use sample data when testing the ADW demos.
