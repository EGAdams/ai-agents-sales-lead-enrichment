---
name: adw-to-n8n
description: Represent an existing ADW in n8n, reuse its phase code, and debug or validate the resulting workflow. Use for ADW-to-n8n demos, ports, and updates to those workflows.
---

# ADW to n8n

1. Read the ADW entry point and its phase implementations. Identify phase inputs, outputs, decision points, retries, and side effects. Determine whether the request calls for a teaching demo or full behavior parity. For a demo, identify any fixture inputs and omitted phases in the delivery.
2. Map meaningful phases to named n8n nodes and use native branches for decisions that should be visible in the editor. Pass phase outputs as JSON so each node's input and output can be inspected. For an existing workflow, preserve the workflow ID and unaffected paths.
3. Reuse existing ADW code. Display a trivial fixed result directly when illustrating workflow shape alone. For reusable Python logic, prefer an existing callable interface. When needed, add a thin adapter with named operations that import the original functions and serialize their existing types. Keep arbitrary commands and caller-selected file paths outside the adapter. Keep related operations together in a service when they share dependencies. Preserve ADW validation and error behavior when porting the corresponding phases.
4. Test adapters directly with fixtures, then run the n8n workflow and check the actual output and selected branch. Cover each meaningful branch with safe inputs and compare to the source when claiming parity. To debug, inspect the first node whose output differs, check its request and upstream JSON, then check the adapter and its service logs.
5. Deliver the editable workflow JSON. When asked to put it into n8n, verify the target instance and project, check for an existing copy, then import or update it there. Verify that the workflow is assigned to that project and provide its direct editor link. Keep demos manual unless activation is requested. Mention where the original code and any adapter live, what was tested, and any demo substitutions.

Read [local n8n setup and examples](references/local-n8n.md) when working on Dad's existing ADW host or diagnosing import, execution, or connectivity problems there.
