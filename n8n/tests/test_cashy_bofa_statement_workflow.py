"""The statement workflow and the adapter agree: every HTTP node calls a real step with exactly the keys that
step's request model accepts, and every wire in the workflow lands on a node that exists. No n8n, no Chrome.

    python3 -m unittest discover -s n8n/tests      (with the adapter's Python, which has pydantic)
"""

import json
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import adw_cashy_login as adapter  # noqa: E402

WORKFLOW = json.loads((HERE.parent / "cashy-bofa-statement.json").read_text())
NODES = {node["name"]: node for node in WORKFLOW["nodes"]}
HTTP = [node for node in WORKFLOW["nodes"] if node["type"] == "n8n-nodes-base.httpRequest"]
KEY = re.compile(r"(?:[{,]\s*)(\w+):")


def sent_keys(node: dict) -> set[str]:
    """The top-level keys of the object an HTTP node sends: `JSON.stringify({ a: x.a, b: x.b })`."""
    body = node["parameters"]["jsonBody"]
    return set(KEY.findall(body[body.index("{"):]))


class WorkflowShapeTests(unittest.TestCase):
    def test_every_wire_lands_on_a_node_that_exists(self) -> None:
        for source, wires in WORKFLOW["connections"].items():
            self.assertIn(source, NODES)
            for output in wires["main"]:
                for wire in output:
                    self.assertIn(wire["node"], NODES, f"{source} -> {wire['node']}")

    def test_every_node_is_reachable_from_the_trigger(self) -> None:
        seen, todo = set(), ["Pick Month"]
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            todo += [wire["node"] for output in WORKFLOW["connections"].get(name, {}).get("main", []) for wire in output]
        self.assertEqual(seen, set(NODES))

    def test_node_names_and_ids_are_unique(self) -> None:
        self.assertEqual(len(NODES), len(WORKFLOW["nodes"]))
        self.assertEqual(len({node["id"] for node in WORKFLOW["nodes"]}), len(WORKFLOW["nodes"]))

    def test_it_starts_from_a_month_form_and_is_not_active(self) -> None:
        self.assertFalse(WORKFLOW["active"])
        triggers = [n["type"] for n in WORKFLOW["nodes"] if n["type"].endswith("Trigger")]
        self.assertEqual(triggers, ["n8n-nodes-base.formTrigger"])
        self.assertIn("webhookId", NODES["Pick Month"])

    def test_the_month_dropdown_offers_the_last_24_months_newest_first(self) -> None:
        (field,) = NODES["Pick Month"]["parameters"]["formFields"]["values"]
        self.assertEqual((field["fieldLabel"], field["fieldType"], field["requiredField"]), ("Month", "dropdown", True))
        options = [o["option"] for o in field["fieldOptions"]["values"]]
        self.assertEqual(len(options), 24)
        back = [int(re.search(r"months: (\d+)", o).group(1)) for o in options]
        self.assertEqual(back, list(range(1, 25)))
        for option in options:
            self.assertIn("toFormat('LLLL yyyy')", option)

    def test_the_request_takes_its_month_from_the_form_field(self) -> None:
        body = NODES["Statement Request"]["parameters"]["jsonOutput"]
        self.assertIn("$('Pick Month').first().json.Month", body)
        self.assertIn("account: '1729'", body)

    def test_switch_outputs_match_their_wires(self) -> None:
        switch = NODES["After get_statement"]
        outputs = len(switch["parameters"]["rules"]["values"]) + 1          # and the fallback
        self.assertEqual(len(WORKFLOW["connections"]["After get_statement"]["main"]), outputs)


class WorkflowMatchesAdapterTests(unittest.TestCase):
    def test_http_nodes_call_only_the_adapter(self) -> None:
        for node in HTTP:
            url = urlparse(node["parameters"]["url"])
            self.assertEqual((url.hostname, url.port), ("127.0.0.1", 5682), node["name"])
            self.assertIn(url.path, adapter.REQUESTS, node["name"])

    def test_each_http_node_sends_what_its_step_takes(self) -> None:
        for node in HTTP:
            model = adapter.REQUESTS[urlparse(node["parameters"]["url"]).path]
            fields = set(model.model_fields)
            required = {name for name, field in model.model_fields.items() if field.is_required()}
            sent = sent_keys(node)
            self.assertLessEqual(sent, fields, f"{node['name']} sends keys the step refuses")
            self.assertLessEqual(required, sent, f"{node['name']} leaves out a required key")

    def test_the_statement_path_is_called_with_the_requests_own_values(self) -> None:
        body = next(n for n in HTTP if n["name"] == "get_statement")["parameters"]["jsonBody"]
        for key in ("session", "period", "account", "again"):
            self.assertIn(f".json.{key}", body)

    def test_every_branch_the_switch_tests_is_a_field_the_adapter_returns(self) -> None:
        reply = adapter.shape_statement("get_statement", "s", {})
        used = set(re.findall(r"\$json\.(\w+)", json.dumps(NODES["After get_statement"]["parameters"])))
        self.assertLessEqual(used, set(reply))
        used = set(re.findall(r"\$json\.(\w+)", json.dumps(NODES["Still Signed In?"]["parameters"])))
        self.assertLessEqual(used, set(adapter.step_reply("still_signed_in", "s", True, "signed_in", "")))

    def test_only_a_sign_in_form_stops_the_run_before_the_statement_step(self) -> None:
        conditions = NODES["Still Signed In?"]["parameters"]["conditions"]["conditions"]
        state = next(c for c in conditions if c["leftValue"] == "={{ $json.state }}")
        self.assertEqual((state["operator"]["operation"], state["rightValue"]), ("notEquals", "signed_out"))
        looks = {"signed_in", "signed_out", "unclear", "failed"}
        self.assertEqual(set(adapter.SignInLook.VERDICTS.values()) | {"failed"}, looks)

    def test_a_month_the_dropdown_offers_is_one_the_adapter_accepts(self) -> None:
        adapter.read_body("/get-statement", {"session": "bati-bofa", "period": "November 2026"})

    def test_it_never_names_a_bank_a_path_or_an_actor(self) -> None:
        text = json.dumps(WORKFLOW)
        for word in ("bank_of_america", "--actor", "/mnt/", "adw_cashy"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
