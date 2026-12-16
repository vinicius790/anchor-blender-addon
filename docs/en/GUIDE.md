> English version of docs/GUIA_DE_USO.md. The pt-BR file is authoritative.

# Usage guide — Catalog Anchor 1.2.0

## 1. Prepare the scene

Catalog Anchor reads the scene; it does not fix it automatically. Before exporting:

1. Separate exportable units into top-level Collections.
2. Use names compatible with the conventions in `CONVENCOES.md`.
3. Assign materials to renderable meshes.
4. Create UVs on the appropriate channel and check whether external textures are accessible or packed.
5. Apply transforms when the pipeline requires normalized pivots and scales.
6. Associate `SOCKET_` objects with the exportable mesh or armature.
7. Make sure each `UCX_`, `UBX_`, `USP_` or `UCP_` object has a corresponding base mesh.
8. Name the additional levels `SM_Nome_LOD1`, `SM_Nome_LOD2`, etc.

## 2. Create a test scene

With Blender installed, run from the repository root:

```bash
blender --background --python examples/blender/create_demo_scene.py -- --output examples/blender/catalog_anchor_demo.blend
```

The example creates an illustrative sphere, its simplified LOD, a `UCX_` collision and a `SOCKET_` Empty. It is an integration fixture, not a commercial asset or a production visual reference.

## 3. Install the add-on

- In Blender 4.2+, open **Edit > Preferences > Get Extensions** or the add-ons page, depending on the version.
- Use **Install from Disk** and choose `release/catalog_anchor-1.2.0-extension.zip`.
- Enable **Catalog Anchor**.
- Open the 3D Viewport and the **Catalog** tab in the Sidebar (`N` key).

The official package validation must be run with the same target Blender:

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
```

The ZIP created by the local packager is useful for installation and testing; Blender's official command is the authority for release validation/build.

## 4. Validate

Use **Validate Scene** for the whole scene, or **Validate Selection + Dependencies** to validate a selection and the recognized dependencies. **Deep Topology Scan** checks topology with BMesh; it may take a while on dense meshes. The dialog accepts **Target Profile** (Godot, Unity, Unreal or Web; the `mobile` and `web_product` profiles can only be selected via `--target` in the headless CLI — in the UI, use the presets with the same name), **Config Preset** and budget limits (triangles, materials, texture; `0` inherits from the profile/preset). UV analyses (texel density, overlap) and the convexity of `UCX_` collisions are only computed when an active rule needs them (for example, a preset with UV limits such as `mobile`); above 50,000 faces (UV) or 2,000 vertices (convexity), the analysis is skipped and no issue is generated.

The structured report is stored in the Text datablock `CatalogAnchor_LastReport`. The levels mean:

- `error`: a problem that blocks the export when `Block if validation fails` is enabled.
- `warning`: the data can be exported, but deserves review.
- `info`: guidance or an observation that does not block.

Preflight does not modify meshes, UVs, materials, transforms or hierarchy.

## 5. Export an asset

Select a base asset and run the export for the target. With **Include Related Helpers**, the add-on tries to include only recognized dependencies: collisions, LODs, parented sockets and directly related armatures. The operator restores the previous selection even when the export fails.

The **Export Animations** option is opt-in and disabled by default. Enable it only when the scene has animations that should be included. In FBX it enables `bake_anim`; in glTF it enables `export_animations`.

The dialog also offers: **Config Preset**, **Exporter** (`Automatic`, `fbx`, `gltf`, `obj`, `usd`, `gltfpack`), budget limits, **Material Sidecar JSON** (`<base>.<engine>.materials.json` for Unreal/Unity/Godot), **Verify glTF**, **Khronos Validator** (uses `gltf_validator` if installed; if missing, it becomes a warning, never a false success) and **HTML Report** (`<base>.<alvo>.report.html`, opened afterwards via **Open HTML Report** in the panel). The written manifest is v3.1.

Each run produces the asset and a `*.catalog.json` sidecar. In separate glTF, the required external buffers/textures remain at their relative paths. Files are generated in staging and published after local verifications; existing files are not overwritten without consent.

## 6. Export Collections

The batch processes each top-level Collection as an independent unit. Collections without an exportable mesh or armature are recorded as skipped. Output names that collide after sanitization receive deterministic suffixes. The batch report is stored in `CatalogAnchor_LastBatchExport`.

## 7. Headless command line

```bash
blender --background cena.blend --python tools/run_headless_export.py -- \
  --target godot --scope selection --output-dir //exports --basename crate
```

For animations:

```bash
blender --background cena_animada.blend --python tools/run_headless_export.py -- \
  --target unreal --scope scene --output-dir //exports --basename character --export-animations
```

`--allow-invalid` disables blocking on preflight errors; it does not remove the errors from the report and should not be used in automated pipelines without an explicit policy.

Configuration and format options: `--preset mobile`, `--config caminho/catalog_anchor.toml` (default: searches from the `.blend`), `--set budget.max_triangles=5000` (repeatable), `--exporter fbx|gltf|obj|usd|gltfpack`, `--export-option CHAVE=VALOR`, `--format FBX|GLB|GLTF`, `--material-sidecar`, `--verify-gltf`, `--khronos [BIN]`, `--report-html` and `--locale pt_BR|en_US`. `--prep-steps` only shows the preview (dry-run) of assisted preparation and never changes the scene. `--list-options` lists profiles, presets and exporters without opening Blender.

## 8. Validate glTF with Khronos

Catalog Anchor's internal verifier is structural and does not cover the whole standard. Install the Khronos glTF Validator separately and run:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation
```

The command exits with an error when the validator reports problems. Without the binary, it reports `SKIPPED`; with `--require`, the absence of the validator is also an error.

## 9. Audit the installation and the package

```bash
python tools/quality_gate.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
python tools/check_release.py release
```

Without Blender, host and schema checks may pass, but the integration steps (`blender_extension_cli`, `blender_integration_suite`, `blender_features_suite`) appear as `not_available` or `not_run`. The report is saved to `QUALITY_REPORT.json`.

## 10. Per-project configuration and presets

Create a commented file next to the `.blend` and adjust it:

```bash
python -m catalog_anchor.core.config init <pasta-do-projeto> --profile unity --preset character
python -m catalog_anchor.core.config check <pasta-do-projeto>     # valida e mostra as opções resolvidas
python -m catalog_anchor.core.config presets                      # lista os presets embutidos
```

Precedence (lowest → highest): profile default < preset < `catalog_anchor.toml` < UI/CLI. Available presets: `character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product` and `mobile` (loaded only by name, never by path). Under `[budget]` are `max_triangles`, `max_materials`, `max_texture_size_px`, `max_file_size_mb`, `max_uv_overlap_ratio`, `min_texel_density_px_per_m`, `max_texel_density_px_per_m` and `max_lod_ratio`; `unset_budget` removes inherited limits. Under `[rules]`, `enabled_groups`/`disabled_groups` turn on and off the groups `animation`, `budget`, `cad`, `collections`, `collision`, `custom_props`, `lod`, `materials`, `modifiers`, `naming`, `shape_keys`, `textures`, `topology` and `uv`; `uv_distortion_check`, `cad_source`, `deep_topology_limit`, `export_format` and `naming_preset` (`unreal`, `unity` or `godot`) complete the options. The schema is `catalog_anchor/schemas/catalog-anchor-config-v1.schema.json`.

The preset budgets are conservative starting points, not engine requirements: adjust them to the project.

## 11. Assisted preparation (opt-in)

**Preview Preparation (Dry Run)** lists what each step would do without touching the scene; **Prepare Assets...** applies the chosen steps (`merge_by_distance`, `remove_loose`, `recalc_normals`, `remove_empty_slots`, `smooth_by_angle`, `origin_to_geometry`, `ground_z0`, `apply_transforms`) and **Undo Preparation** restores the session's backups. None of this runs during validation.

## 12. HTML report

The report is a single HTML file with no external resources (asset summary, issues by severity, materials/textures BOM, meshes and files with their SHA-256 hashes). It can also be generated from an existing manifest:

```bash
python -m catalog_anchor.core.report_html --help
```

## 13. Opt-in integrations, MCP and optimization

- **Kitsu/Zou:** `python -m catalog_anchor.integrations.kitsu manifesto.catalog.json --task-id <uuid>` shows the plan (dry-run); `--publish` sends it. Credentials come from environment variables and never go into the manifest or the log.
- **Webhook:** `python -m catalog_anchor.integrations.webhook --result r.json` (dry-run); `--send` sends it (formats `generic`, `slack`, `discord`; optional HMAC).
- **MCP server:** `python tools/mcp_server.py --workspace <pasta>`; typed tools (`validate_manifest`, `summarize_report`, `list_profiles`, `export_headless`) over stdio, with no arbitrary execution. The agent skill is at `skills/catalog-anchor/SKILL.md`.
- **gltfpack (optional):** `python tools/optimize_glb.py exports/ --profile web` (meshopt/KTX2 compression with an external executable; the original is preserved and `--restore` brings it back). Without the executable, the step is skipped or reported as unavailable.

These integrations use the network only when the explicit option is passed; the `network` permission is declared in the extension's manifest.

## 14. Functions available only as a Python API

Exporting from temporary copies (`application/temp_copy_export.py`) and advanced scoping by tag/Collection/property (`core/scope.py`) do not yet have a panel button or a headless CLI flag; use them from Python scripts inside Blender.

The pre-export snapshot of the `.blend` (`application/pre_export_snapshot.py`) is optional and off by default. In the export panel, choose under "Pre-export Snapshot" between Off, Version (`_vNNN`), Timestamp or Deduplicated store. In the headless CLI, use `--pre-export-snapshot version|timestamp|store`. The snapshot requires the `.blend` to be saved; the hash is recorded in `artifacts.pre_export_snapshot` of the manifest.

## 15. Export from a temporary copy

The **Export From Temporary Copy** operator (catalog_anchor.export_temp_copy) exports the selection from temporary copies, without changing the original scene. Selection, edit mode and names are restored at the end, even on error. Use it when the export requires transformations (pivots, applying transforms) that must not affect the original objects.

## 16. Full operator index

| Identifier (l_idname) | UI label | Module |
|---|---|---|
| `catalog_anchor.export_temp_copy` | Export From Temporary Copy | `advanced_export_op.py` |
| `catalog_anchor.preview_scope` | Preview Scope | `advanced_export_op.py` |
| `catalog_anchor.export_scope` | Export Scope | `advanced_export_op.py` |
| `catalog_anchor.batch_export_start` | Batch Export with Progress | `batch_op.py` |
| `catalog_anchor.batch_export_monitor` | Monitor Batch Export | `batch_op.py` |
| `catalog_anchor.batch_export_cancel` | Cancel Batch | `batch_op.py` |
| `catalog_anchor.batch_export_retry` | Retry Failed Collections | `batch_op.py` |
| `catalog_anchor.export_selection` | Export Selection | `export_op.py` |
| `catalog_anchor.export_collections` | Batch Export Collections | `export_op.py` |
| `catalog_anchor.open_report` | Open HTML Report | `export_op.py` |
| `catalog_anchor.mark_problem_materials` | Mark Problem Materials | `material_marks_op.py` |
| `catalog_anchor.clear_material_marks` | Clear Material Marks | `material_marks_op.py` |
| `catalog_anchor.prepare_assets` | Prepare Assets | `prepare_op.py` |
| `catalog_anchor.undo_preparation` | Undo Preparation | `prepare_op.py` |
| `catalog_anchor.load_report_viewer` | Load Report | `report_viewer_op.py` |
| `catalog_anchor.go_to_object` | Go to Object | `report_viewer_op.py` |
| `catalog_anchor.validate_scene` | Validate Scene | `validate_op.py` |
