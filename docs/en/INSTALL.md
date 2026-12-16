> English version of docs/INSTALACAO.md. The pt-BR file is authoritative.

# Installation, usage and development — Catalog Anchor 1.2.0

## Requirements

- Blender with `bpy` and the FBX/glTF operators available; the availability of these operators may depend on the version/installation.
- Python 3.11+ to test the core outside Blender.
- Development dependencies: `pytest`, `jsonschema`, `coverage`, `ruff` and `build` in the `dev` extra.

The manifest keeps the minimum `blender_version_min = 4.2.0` for historical compatibility; this does not mean that the 4.2 line is under active support or that any version has been tested. See the policy in `LIMITATIONS.md`.

## Installing the add-on

1. Use `release/catalog_anchor-1.2.0-extension.zip`.
2. In Blender, install the ZIP through the **Install from Disk** flow available in your version.
3. Enable Catalog Anchor.
4. In the 3D Viewport, press `N` and open the **Catalog** tab.

To generate the local package:

```bash
python tools/pack_extension.py --output release/catalog_anchor-1.2.0-extension.zip
```

To validate/build using Blender's official CLI:

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
```

The local packager ensures the ZIP structure; it does not replace the official validation.

## Basic workflow

1. Organize each asset into a top-level Collection.
2. Follow `docs/CONVENCOES.md`.
3. Assign material, UVs and accessible textures.
4. Run **Validate Scene** or **Validate Selection + Dependencies**.
5. Fix the `error`s; review the `warning`s before exporting.
6. For a single unit, select the asset and use **Export Selection**.
7. For multiple units, use **Batch Export Collections**.
8. Review the `.fbx`/`.glb`/`.gltf` files, the auxiliary resources and the `.catalog.json` manifest.

## Options

- **Include Related Helpers:** adds dependencies known by convention. It does not include arbitrary helpers.
- **Block if validation fails:** blocks the export if there are preflight errors.
- **Overwrite Existing Files:** disabled by default; use only when you want to replace files.
- **Export Animations:** opt-in and disabled by default; enables `bake_anim` in FBX or `export_animations` in glTF. The animation scene needs real validation.
- **Deep Topology Scan:** uses BMesh to count non-manifold/degenerate elements; it may take a while on dense meshes.
- **Config Preset / Exporter / budget limits:** choose a preset (`character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product`, `mobile`), the registry exporter (`fbx`, `gltf`, `obj`, `usd`, `gltfpack`) and limits that override the profile; `catalog_anchor.toml` next to the `.blend` is also read (precedence: profile < preset < project < dialog).
- **Material Sidecar JSON / Verify glTF / Khronos Validator / HTML Report:** optional artifacts and checks; the Khronos Validator only runs if it is installed.

## Reports

- `CatalogAnchor_LastReport`: scene/selection validation.
- `CatalogAnchor_LastExport`: individual run.
- `CatalogAnchor_LastBatchExport`: status per Collection.
- `<base>.<alvo>.report.html`: standalone HTML report next to the manifest (**Open HTML Report** in the panel).

Files are published to the destination defined in the dialog, by default `//catalog_anchor_exports/` relative to the `.blend`.

## Example scene

```bash
blender --background --python examples/blender/create_demo_scene.py -- --output examples/blender/catalog_anchor_demo.blend
```

This fixture generates an illustrative mesh, LOD1, a UCX collision and a parented socket. It is not a commercial asset.

## Headless export

```bash
blender --background cena.blend --python tools/run_headless_export.py -- \
  --target godot --scope selection --output-dir //exports --basename crate
```

Options: `--target` (profiles from `--list-options`: `unreal`, `unity`, `godot`, `web`, `mobile`, `web_product`), `--scope scene|selection`, `--format FBX|GLB|GLTF` (following the profile), `--overwrite`, `--allow-invalid`, `--export-animations`, `--preset`, `--config`, `--set CHAVE=VALOR`, `--exporter`, `--export-option`, `--material-sidecar`, `--verify-gltf`, `--khronos`, `--report-html`, `--locale` and `--prep-steps` (preview only). Details in `docs/GUIA_DE_USO.md`.

## Tests and quality gate

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python tools/quality_gate.py
```

With Blender:

```bash
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
```

Without Blender, the gate records the integration as `not_available` (binary missing) or `not_run` (not requested), never as success. If `pytest` is not installed, use `--test-command` with a compatible runner; the report records the command used.

## Khronos glTF Validator

Install the official binary separately and run:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation --require
```

Catalog Anchor performs a local structural preflight, not a full implementation of the glTF 2.0 specification.

## Repository ZIP

```bash
python tools/package_project.py --output ../Catalog-Anchor-1.2.0.zip
```

The packager excludes caches, temporary files and build outputs; it includes sources, tests, docs, fixtures, the master plan and the `release/` artifacts, and generates a separate SHA-256 file. To regenerate the `release/` artifacts (extension ZIP, wheel, `SHA256SUMS.txt`) and check that they are not out of date, see `release/README.md` and `docs/RELEASE_CHECKLIST.md`.

## Diagnostics and removal

See `LIMITATIONS.md` and `QUALITY_REPORT.json`. Operator failures appear as `EXPORT_*` issues; a missing exporter must be fixed by installing or enabling the corresponding Blender extension. Disabling the add-on does not automatically delete the exported files.
