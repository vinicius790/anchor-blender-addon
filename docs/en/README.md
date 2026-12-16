> English version of README.md. The pt-BR file is authoritative.

# Catalog Anchor — Blender Asset Pipeline

**Version: 1.2.0** · **Blender extension** · **MIT license preserved**

Catalog Anchor is a Python extension for Blender that prepares 3D assets for export with preflight checks, naming conventions, verification of transforms, geometry, UVs, materials and dependencies, target profiles, and versioned JSON manifests. Its scope includes Unreal Engine, Unity, Godot and Web, using the FBX and glTF/GLB export operators of Blender.

The product is not a modeler, renderer, game engine, universal material converter or complete normative validator of the target formats. Validation does not automatically modify the scene; findings are reported for the artist's/technician's decision.

> **Release status:** 1.2.0 expands the architecture, the host tests and the research traceability, and receives, under "Unreleased" in `CHANGELOG.md`, the application of the development plan (per-project configuration, presets, geometry/data rules, OBJ/USD/gltfpack exporters, manifest 3.1, opt-in integrations). The `QUALITY_REPORT.json` report records exactly which checks were run and the actual test count. Real integration with Blender and engine importers still depends on external executables; it is not declared as approved without execution. Items that depend on Blender, engines, network or external tools are honestly listed in `LIMITATIONS.md` and `docs/IMPLEMENTATION_STATUS.md`.

## What version 1.2.0 adds

- Integrated research library, audited from the received `Blender.rar`, keeping the original RAR and the provenance of the files.
- Deduplicated bibliographic catalog: 74 original occurrences preserved and 40 unique title/URL pairs; fields without evidence remain empty.
- Audit of divergent names, hashes of duplicate PDFs, irrelevant documents and template sheets.
- Reproducible host benchmark of the core: validation of `SceneFacts` and manifest construction, with warm-up, several samples, median, p95, throughput and environment context.
- Concrete functional specification in `docs/SPEC.md` and technical decisions that separate evidence, requirement and implementation.

## Add-on features

- **Preflight:** names, local/world transforms, scale/rotation, geometry, UV layers, material slots/materials, external textures, visibility and Collections.
- **Rules by group (`core/rules_geometry.py`, `core/rules_data.py`):** UV (texel density, overlap, outside [0,1], opt-in distortion), collision convexity `UCX_`, LOD ratio/pivot/dimensions, modifiers and linked duplicates, shape keys, topology with a cost limit, budgets (triangles, materials, texture, MB), CAD, object↔data name, nested Collections, node groups not exportable to glTF, and custom properties. Each group can be turned on or off by configuration; the codes are stable (`docs/CONVENCOES.md`).
- **Configuration and presets:** per-project `catalog_anchor.toml` (schema in `catalog_anchor/schemas/`) and presets `character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product` and `mobile`, with precedence profile < preset < project < UI/CLI (`python -m catalog_anchor.core.config --help`).
- **Naming presets:** Unreal (`SM_`/`SK_`, collisions, LOD, materials), Unity and Godot conventions, selected with `rules.naming_preset`.
- **Optional topology:** counting of non-manifold edges and degenerate faces via BMesh; inspection can be costly on dense meshes and respects a configurable limit.
- **Asset relationships:** resolution by convention for collisions `UCX_`, `UBX_`, `USP_`, `UCP_`, LODs, sockets and rigs; `core/scope.py` resolves advanced scopes by tag/Collection/property (Python API).
- **Snapshots:** pure Python DTOs with transforms, dimensions, geometry counts, modifiers, shape keys, materials, nodes, images, Collections, custom properties and basic scene parameters.
- **Profiles:** Unreal, Unity, Godot, Web, `mobile` and `web_product` (reference budgets; in the panel, the last two are applied through the presets of the same name, and as `--target` in the headless CLI); FBX axis options separate from the glTF convention.
- **Export:** exporter registry — FBX, glTF/GLB, OBJ/MTL, USD/USDA/USDC/USDZ and glTF + optional external `gltfpack` — requiring a success status and local structural verification of the artifact; no placeholder files.
- **Materials:** PBR report in the manifest (`constant` × `not_evaluated`) and a JSON sidecar per engine (Unreal/Unity/Godot), without evaluating the node graph.
- **Assisted preparation (opt-in):** merge by distance, normals, origin, apply transforms, etc., with dry-run, preview and undo; never runs during validation.
- **Opt-in animation:** off by default.
- **Batch by Collection:** isolated export, safe output names and a report per unit (sequential; no cancellation/retry).
- **Controlled publishing:** staging, SHA-256, confined paths, opt-in overwriting and rollback of failures during commit.
- **Manifest v3.1:** JSON Schema Draft 2020-12, asset/output metadata, `custom_props`, `materials`, `.blend` hash/version, external verification fields and known migrations v1 → v2 → v3 → v3.1.
- **HTML report:** standalone document (materials/textures BOM, issues, hashes) generated from the manifest, in pt_BR or en_US.
- **Opt-in integrations:** publishing to Kitsu/Zou and webhook (dry-run by default; `network` permission declared), and a typed MCP server over stdio.
- **Tools:** headless export, quality gate, `check_release`, SBOM, extension repository, optional Khronos Validator, optional `gltfpack` optimization, host benchmark and packagers.
- **Library without a UI button:** exporting from temporary copies and SRT/JSON captions are available as a Python API (see `LIMITATIONS.md`). The pre-export snapshot (`_vNNN`, timestamp or deduplicated store) is opt-in in the panel and in the CLI (`--pre-export-snapshot`).
- **Video showcase (F7):** `tools/showcase.py` generates the 720×1280 / 30 fps preset (H.264 + AAC) with the FFmpeg bundled in Blender, clay and wireframe reveals, an 8 s pair per asset, a step template and stress scenes; see `docs/showcase/README.md`.

## Formats and targets

| Profile | Default | Formats | Note |
|---|---|---|---|
| Unreal Engine | FBX | FBX | Import and the UCX/LOD/socket conventions need validation in the target Unreal project. |
| Unity | FBX | FBX, GLB, glTF | GLB/glTF requires a suitable importer installed in the Unity project. |
| Godot | GLB | GLB, glTF | glTF uses Y-up and +Z-forward; confirm transform/import in the target version. |
| Web | GLB | GLB, glTF | The runtime must support the declared extensions and resource references. |
| Mobile | GLB | GLB, glTF, FBX | Conservative budget (15 thousand triangles, 3 materials, 1024 px textures, 8 MB). |
| Web product (`web_product`) | GLB | GLB | Lightweight GLB for a product viewer; `gltfpack` compression is external and optional. |

Registry exporters (`exporter` in the operator, `--exporter` in the CLI): `fbx`, `gltf`, `obj`, `usd` and `gltfpack`. OBJ and USD use Blender's official operators and only have local structural verification.

The add-on does not install importers/plugins in the engines. Local structural validation does not guarantee import or an identical appearance in the final runtime.

## Installation

1. Use `release/catalog_anchor-1.2.0-extension.zip` (check the SHA-256 in `release/SHA256SUMS.txt`).
2. In Blender, open Preferences and use **Install from Disk** (or the flow corresponding to the installed version).
3. Enable **Catalog Anchor**.
4. In the 3D Viewport, press `N` and open the **Catalog** tab.

The wheel in `release/` is an optional Python distribution; **it does not replace the installable ZIP of the Blender extension**.

## Recommended workflow

1. Organize each exportable unit into a top-level Collection.
2. Apply the conventions documented in `docs/CONVENCOES.md`.
3. Prepare UVs, materials and images; pack or make available the referenced textures.
4. Optional: generate a `catalog_anchor.toml` next to the `.blend` (`python -m catalog_anchor.core.config init <pasta-do-projeto>`) and/or choose a preset in the dialog; details in `docs/GUIA_DE_USO.md`.
5. Run **Validate Scene**.
6. Export the selection or use **Batch Export Collections**.
7. Check the asset, the auxiliary files, the `.catalog.json` manifest and the HTML report.
8. Validate GLB/glTF with the Khronos Validator and import the asset into a test engine project before release.

## Git and GitHub

The repository includes `.github/` with host CI, Dependabot and contribution templates. The `.git/` of this delivery is a newly initialized local repository; the source RAR did not contain the original Git history, so earlier commits and remotes could not be recovered. See `docs/GIT_E_GITHUB.md`.

## Development and verification

Install the development dependencies:

```bash
python -m pip install -e ".[dev]"
```

Host tests and quality gate:

```bash
python -m pytest -q
python tools/quality_gate.py
```

The gate writes `QUALITY_REPORT.json` (with the actual test count) and checks the version, freshness and audit of the `release/` artifacts, the SBOM and the extension repository index. If `pytest` is not installed, use `--test-command` with a compatible runner; missing tools appear as `not_available`, never as approved.

Core benchmark, without Blender:

```bash
python tools/benchmark_core.py --objects 100,1000,5000 --runs 5 --warmup 1 --target godot
```

This benchmark measures only the validation of synthetic snapshots and the construction of the manifest. It does not measure BMesh, bpy, serialization, engines, rendering or energy use. See `benchmarks/README.md`.

Bibliographic catalog and audit of the research collection:

```bash
python tools/build_research_catalog.py
python tools/audit_research_archive.py --help   # identidade por hash/metadados dos arquivos do .rar/.zip, sem extrair para disco
```

Official extension validation/build and real suites (Blender installed):

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
```

Validation of real glTF/GLB files:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation
```

Packaging and release (offline, reproducible; `SOURCE_DATE_EPOCH` pins the dates):

```bash
python tools/pack_extension.py --output release/catalog_anchor-1.2.0-extension.zip
python tools/build_wheel.py --output-dir release
python tools/check_release.py release            # auditoria de pacote, binários, permissões e SHA256SUMS
python tools/sbom.py --help                      # SBOM CycloneDX 1.5
python tools/build_extension_repo.py --help      # index.json para GitHub Pages
python tools/package_project.py --include-git --output ../Catalog-Anchor-1.2.0-COM-GIT-E-GITHUB.zip
```

Headless export, optional optimization and agents:

```bash
blender --background cena.blend --python tools/run_headless_export.py -- --target godot --output-dir //exports --preset mobile
python tools/optimize_glb.py exports/ --profile web         # gltfpack externo opcional
python tools/mcp_server.py --help                           # servidor MCP tipado (stdio); skill em skills/catalog-anchor/
python -m catalog_anchor.integrations.kitsu --help          # opt-in, dry-run por padrão
python -m catalog_anchor.integrations.webhook --help        # opt-in, dry-run por padrão
python -B -m catalog_anchor.i18n --check                    # catálogo pt_BR/en_US completo
```

## Project structure

```text
Catalog-Anchor-1.2.0/
├── .git/                 # Repositório Git local reinicializado para esta entrega
├── .github/              # CI, Dependabot e templates de contribuição
├── catalog_anchor/       # Add-on: core puro, adapters/blender, application, exporters, integrations,
│                         # operators, ui, i18n, presets/*.json e schemas/*.json (todos empacotados)
├── docs/                 # Especificação, arquitetura, decisões e guias
├── examples/             # Fixtures JSON e cena Blender demonstrativa
├── fixtures/             # Artefatos binários existentes preservados
├── host-tests/           # Testes Python independentes de Blender
├── tests/blender/        # Suítes run_suite.py e run_suite_features.py (exigem Blender real)
├── tools/                # Quality gate, benchmark, catálogos e empacotamento
├── benchmarks/           # Metodologia e resultados host
├── skills/               # Skill de agente (catalog-anchor) para uso com o servidor MCP
├── research/             # Acervo recebido, auditoria e catálogo bibliográfico
├── release/              # ZIP de extensão e wheel Python
├── LICENSE               # Licença MIT original
├── LIMITATIONS.md        # Estado de verificação e limitações
└── pyproject.toml
```

## Integrated research

The material received in `Blender.rar` was not a corpus of 1,000 independent works on Blender. The audit found 74 bibliographic occurrences (40 unique pairs), 11 binary-identical PDFs with the content of a Green Software Lab report, two identical volumes on traffic flow modeling, and ten methodological template sheets. The only PDF with content directly about Blender is a historical 2015 study on Cycles/MIC. See `research/SOURCE_AUDIT.md` before reusing any reference.

The research was applied only where it supports a decision: a repeatable benchmark, a focus on profiling and measured optimization, preservation of the decoupled architecture, and a bibliographic catalog with provenance. Studies on game design, UX, education and procedural generation remain indirect references, not new requirements for the add-on.

## Specification, support and limits

- Functional contracts: `docs/SPEC.md`.
- Architecture: `docs/ARQUITETURA.md`.
- Usage, configuration and presets: `docs/GUIA_DE_USO.md`; conventions and issue codes: `docs/CONVENCOES.md`.
- Implementation matrix and plan: `docs/IMPLEMENTATION_STATUS.md`, `docs/PLANO_STATUS.md`; tests and gates: `docs/TESTES_E_QUALIDADE.md`.
- Decisions: `docs/DECISOES_TECNICAS.md`.
- Inventory and traceability of the research: `research/`.
- Actual state of the verifications: `QUALITY_REPORT.json` and `LIMITATIONS.md`.

The MIT license was preserved; no license of the bibliographic material was changed. The Cycles PDF was included because the cover of the copy provided declares CC BY 4.0. The original RAR was preserved without changing its contents.
