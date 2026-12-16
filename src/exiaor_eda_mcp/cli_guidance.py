"""Official editor and command-line tool guidance."""

CLI_GUIDANCE = """Use the official JLCEDA Pro CLI for live editor actions.
1. Saved local .eprj3 inventory or rules: eprj3_check. Set validate=true for official format checks.
   Check state and coverage. An incomplete check cannot pass. Disk data excludes unsaved changes.
2. Native comparison or exports of a trusted saved schematic: eprj3_review on a temporary copy.
   Only request formats for explicit exports with a new report_dir outside the project.
   Graphics are per page. BOM and netlist are per schematic. The netlist identifies the copy.
3. Live schematic tree or active page evidence: jlceda_cli_sessions then jlceda_cli_inspect.
   Use an explicit alive CLI session_id. For page evidence also pass project_id and document_id.
4. For live actions and selection use eda_sessions then eda_documents. Choose an explicit visible
   session, project and document. Never choose a target by title.
   If a target is missing or ambiguous, stop. Never silently substitute disk for live state, switch
   windows or retry an uncertain operation through another channel.
   Use eda_selection for the active schematic/PCB tab. To change selection, pass its exact
   primitive_ids to eda_select as expected_primitive_ids and verify the returned selection.
5. To check persistence of an edited local schematic, keep only that editable tab open.
   Hold eda_document_claim through completion and prevent manual edits. Use the post-edit
   schematic_snapshot(include_semantics=False) fingerprint with schematic_save_reopen_verify.
   After a patched schematic_text_patch step, also pass its job_id as text_patch_job_id.
   Inspect engineering_job_status for result.persistence_verified and, for linked edits,
   result.edit_receipt_verified. Embedded device checks require saved local definitions."""
