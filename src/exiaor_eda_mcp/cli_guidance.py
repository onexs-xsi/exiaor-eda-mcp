"""Official editor and command-line tool guidance."""

CLI_GUIDANCE = """Prefer the user's open, visible online window. Never switch modes, list unrelated projects or
open by guessing an ID/path. If a project is absent ask the user to specify it.
Disk tools require local_files=user_selected or user_confirmed for ALL input paths.
Before opening any local project or copy (including previews, native inspections and creation),
warn that EDA may change ALL windows from online to half-offline. For an explicit request to
OPEN the exact project, notify without asking again and set local_open=user_requested.
Otherwise ask, wait for consent and set local_open=user_confirmed. A path alone is not open consent.
Never automatically retry a refusal or treat approval of a write as permission to open other projects.
1. Saved local .eprj3 inventory or rules: eprj3_check. Set validate=true for official format checks.
   Check state and coverage. An incomplete check cannot pass. Disk data excludes unsaved changes.
2. Native comparison or exports of a trusted saved schematic: eprj3_review on a temporary copy.
   Only request formats for explicit exports with a new report_dir outside the project.
   Graphics are per page. BOM and netlist are per schematic. The netlist identifies the copy.
   For a new schematic-only output use eprj3_edit with source and document_id from eprj3_check.
   Omit edit for inventory, add one edit for preview. Inspect the full plan (artifact_slice if needed).
   After approval send that same edit with review_token and a new output_dir outside the original.
   A module request runs its steps on a disposable copy for preview. Review the netlist delta, terminal
   contacts and layout hints. Use explicit allow_connectivity_change for connect, markers or no_connect.
   Pin the last output_fingerprint via expected_source_fingerprint when editing a copy again. Inspect
   net_display_review against net_visibility_differences in plan/readback. Visibility can differ on disk.
   Removal and net changes also need allow_remove or allow_connectivity_change. Retain the source.
   Check verified_persistence and keep receipt_sha256 separately. Use eprj3_verify on source and copy
   with expected_receipt_sha256 for a local disk comparison. If interrupted, inspect output before retrying.
   eprj3_diff compares fresh manufacturing exports of two saved projects in private renderers.
   Check groups, changed terminals and exclusions. The comparison is independent of the offline receipt.
   eprj3_create builds a blank named folder with ordered pages. Use its page IDs and schematic ID.
   eprj3_design compiles selected component_inspect records for blank sheets. Review the draft first.
   Pass its changes to eprj3_project. Set checks with exact pins, devices and native_drc as appropriate.
   eprj3_project reads every asset in a dedicated trusted project folder. Preview changes.layout and
   changes.edits, or use {} for an unchanged handoff. Inspect project_files, pdf_labels, shared_nets
   and approvals. After approval resend with a new output_dir and review_token. Use eprj3_audit
   on that directory with the separately kept receipt_sha256. Pass output_manifest_sha256 as
   expected_source_manifest_sha256 when starting another transaction on its project subdirectory.
3. Live schematic tree or active page evidence: jlceda_cli_sessions then jlceda_cli_inspect.
   Use an explicit alive CLI session_id. For page evidence also pass project_id and document_id.
4. For live actions and selection use eda_sessions then eda_documents. Choose an explicit visible
   session, project and document. Never choose a target by title.
   If a target is missing or ambiguous, stop. Never silently substitute disk for live state, switch
   windows or retry an uncertain operation through another channel.
   Use eda_selection for the active schematic/PCB tab. To change selection, pass its exact
   primitive_ids to eda_select as expected_primitive_ids and verify the returned selection.
5. Preview schematic_save_scope. Check project_storage and conflicts before editing.
   Prefer a single editable tab. For approved multi-page saves of one schematic, lease
   and review all pages, reactivate the target and supply allow_schematic_save_all=true,
   scope_id and sibling_fingerprints. Verify siblings_verified. First saves of placement
   and replacement receipts require a single editable page.
   Hold eda_document_claim through completion and prevent manual edits. Use the post-edit
   schematic_snapshot(include_semantics=False) fingerprint with schematic_save_reopen_verify.
   Include just one matching job receipt from the same client and window. For a patched
   schematic_text_patch step pass text_patch_job_id and verify edit_receipt_verified.
   For component_place use placement_job_id and check placement_layout_review_required.
   For a complete schematic_component_replace_apply use replacement_job_id and check
   replacement_on_disk_verified (folder) or replacement_in_export_verified (project_export).
   A replacement may already have changed the local file. Only claim local persistence
   if engineering_job_status reports result.persistence_verified. For non_folder only,
   verification=project_export requires permission to download the active project and
   verifies the reopened editor and exported target page. Apply inherits this choice
   from the reviewed plan. Use the same mode for TEXT and its save. Check acceptance
   verified_editor_roundtrip, project_export_verified and net_visibility_differences.
   Disk writes and remote sync remain unconfirmed in that mode. Investigate any
   ambiguous write before another attempt.
6. For edits that save and reopen automatically, preview with the current fingerprint first.
   Use schematic_wire_inventory and schematic_wire_plan for named wires, pin connections
   and complete page net renames. Non-folder projects can be inspected with the wire
   inventory. disk_identity_verified=false identifies live-only measurements.
   Use schematic_component_transform_plan for connected poses,
   schematic_component_remove_plan for isolated instances and schematic_graphics_plan
   for independent artwork. Review every affected ID before the corresponding apply call.
   Use the same client, exact lease and exclusive editor control. Do not run a second save.
   Inspect the project netlist and visual review separately."""
