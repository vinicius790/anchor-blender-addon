# Guia de uso — Catalog Anchor 1.2.0

## 1. Preparar a cena

O Catalog Anchor lê a cena, não a corrige automaticamente. Antes de exportar:

1. Separe unidades exportáveis em Collections de primeiro nível.
2. Use nomes compatíveis com as convenções em `CONVENCOES.md`.
3. Atribua materiais a meshes renderizáveis.
4. Crie UVs no canal adequado e confira se texturas externas estão acessíveis ou empacotadas.
5. Aplique transforms quando o pipeline exigir pivôs e escalas normalizados.
6. Relacione `SOCKET_` ao mesh ou armature exportável.
7. Garanta que cada `UCX_`, `UBX_`, `USP_` ou `UCP_` possua mesh-base correspondente.
8. Nomeie os níveis adicionais `SM_Nome_LOD1`, `SM_Nome_LOD2` etc.

## 2. Criar uma cena de teste

Com o Blender instalado, execute na raiz do repositório:

```bash
blender --background --python examples/blender/create_demo_scene.py -- --output examples/blender/catalog_anchor_demo.blend
```

O exemplo cria uma esfera ilustrativa, seu LOD simplificado, uma colisão `UCX_` e um Empty `SOCKET_`. É uma fixture de integração, não um asset comercial nem uma referência visual de produção.

## 3. Instalar o add-on

- No Blender 4.2+, abra **Edit > Preferences > Get Extensions** ou a página de add-ons conforme a versão.
- Use **Install from Disk** e escolha `release/catalog_anchor-1.2.0-extension.zip`.
- Ative **Catalog Anchor**.
- Abra o Viewport 3D e a aba **Catalog** na Sidebar (tecla `N`).

A validação oficial do pacote deve ser executada com o mesmo Blender alvo:

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
```

O ZIP criado pelo empacotador local é útil para instalação e teste; o comando oficial do Blender é a autoridade de validação/build de release.

## 4. Validar

Use **Validate Scene** para a cena inteira ou **Validate Selection + Dependencies** para validar uma seleção e as dependências reconhecidas. **Deep Topology Scan** verifica topologia com BMesh; pode demorar em meshes densas. O diálogo aceita **Target Profile** (Godot, Unity, Unreal ou Web; os perfis `mobile` e `web_product` só são selecionáveis por `--target` na CLI headless — na UI use os presets de mesmo nome), **Config Preset** e limites de orçamento (triângulos, materiais, textura; `0` herda do perfil/preset). Análises de UV (texel density, overlap) e a convexidade de colisões `UCX_` só são calculadas quando alguma regra ativa precisa delas (por exemplo, um preset com limites de UV como o `mobile`); acima de 50 000 faces (UV) ou 2 000 vértices (convexidade) a análise é pulada e nenhuma issue é gerada.

O relatório estruturado fica no Text datablock `CatalogAnchor_LastReport`. Os níveis significam:

- `error`: problema que bloqueia a exportação quando `Block if validation fails` está ativo.
- `warning`: o dado pode ser exportado, mas merece revisão.
- `info`: orientação ou observação sem bloqueio.

O preflight não modifica meshes, UVs, materiais, transforms nem hierarquia.

## 5. Exportar um asset

Selecione um asset-base e acione o destino. Com **Include Related Helpers**, o add-on tenta incluir apenas dependências reconhecidas: colisões, LODs, sockets parentados e armatures diretamente relacionados. O operador restaura a seleção anterior mesmo quando a exportação falha.

A opção **Export Animations** é opt-in e desabilitada por padrão. Ative-a somente quando a cena possuir animações que devam ser incluídas. Em FBX ela habilita `bake_anim`; em glTF ela habilita `export_animations`.

O diálogo também oferece: **Config Preset**, **Exporter** (`Automatic`, `fbx`, `gltf`, `obj`, `usd`, `gltfpack`), limites de orçamento, **Material Sidecar JSON** (`<base>.<engine>.materials.json` para Unreal/Unity/Godot), **Verify glTF**, **Khronos Validator** (usa o `gltf_validator` se instalado; ausente vira aviso, nunca sucesso falso) e **HTML Report** (`<base>.<alvo>.report.html`, aberto depois por **Open HTML Report** no painel). O manifesto gravado é o v3.1.

Cada execução produz o ativo e um sidecar `*.catalog.json`. Em glTF separado, buffers/texturas externos necessários permanecem em seus caminhos relativos. Os arquivos são gerados em staging e publicados após verificações locais; arquivos existentes não são sobrescritos sem consentimento.

## 6. Exportar Collections

O batch processa cada Collection de primeiro nível como uma unidade independente. Collections sem mesh ou armature exportável são registradas como ignoradas. Nomes de saída que colidem após sanitização recebem sufixos determinísticos. O relatório do lote fica em `CatalogAnchor_LastBatchExport`.

## 7. Linha de comando headless

```bash
blender --background cena.blend --python tools/run_headless_export.py -- \
  --target godot --scope selection --output-dir //exports --basename crate
```

Para animações:

```bash
blender --background cena_animada.blend --python tools/run_headless_export.py -- \
  --target unreal --scope scene --output-dir //exports --basename character --export-animations
```

`--allow-invalid` desativa o bloqueio por erros no preflight; não elimina os erros do relatório e não deve ser usado em pipelines automatizados sem política explícita.

Opções de configuração e formato: `--preset mobile`, `--config caminho/catalog_anchor.toml` (padrão: busca a partir do `.blend`), `--set budget.max_triangles=5000` (repetível), `--exporter fbx|gltf|obj|usd|gltfpack`, `--export-option CHAVE=VALOR`, `--format FBX|GLB|GLTF`, `--material-sidecar`, `--verify-gltf`, `--khronos [BIN]`, `--report-html` e `--locale pt_BR|en_US`. `--prep-steps` mostra apenas a pré-visualização (dry-run) da preparação assistida e nunca altera a cena. `--list-options` lista perfis, presets e exportadores sem abrir o Blender.

## 8. Validar glTF com Khronos

O verificador interno do Catalog Anchor é estrutural e não cobre todo o padrão. Instale o Khronos glTF Validator separadamente e execute:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation
```

O comando encerra com erro quando o validador reporta problemas. Sem o binário, ele sinaliza `SKIPPED`; com `--require`, a ausência do validador também é erro.

## 9. Auditar a instalação e o pacote

```bash
python tools/quality_gate.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
python tools/check_release.py release
```

Sem Blender, as verificações de host e de schema podem passar, mas as etapas de integração (`blender_extension_cli`, `blender_integration_suite`, `blender_features_suite`) aparecem como `not_available` ou `not_run`. O relatório é salvo em `QUALITY_REPORT.json`.

## 10. Configuração por projeto e presets

Crie um arquivo comentado ao lado do `.blend` e ajuste-o:

```bash
python -m catalog_anchor.core.config init <pasta-do-projeto> --profile unity --preset character
python -m catalog_anchor.core.config check <pasta-do-projeto>     # valida e mostra as opções resolvidas
python -m catalog_anchor.core.config presets                      # lista os presets embutidos
```

Precedência (menor → maior): padrão do perfil < preset < `catalog_anchor.toml` < UI/CLI. Presets disponíveis: `character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product` e `mobile` (carregados só pelo nome, nunca por caminho). Em `[budget]` ficam `max_triangles`, `max_materials`, `max_texture_size_px`, `max_file_size_mb`, `max_uv_overlap_ratio`, `min_texel_density_px_per_m`, `max_texel_density_px_per_m` e `max_lod_ratio`; `unset_budget` remove limites herdados. Em `[rules]`, `enabled_groups`/`disabled_groups` ligam e desligam os grupos `animation`, `budget`, `cad`, `collections`, `collision`, `custom_props`, `lod`, `materials`, `modifiers`, `naming`, `shape_keys`, `textures`, `topology` e `uv`; `uv_distortion_check`, `cad_source`, `deep_topology_limit`, `export_format` e `naming_preset` (`unreal`, `unity` ou `godot`) completam as opções. O schema documental é `catalog_anchor/schemas/catalog-anchor-config-v1.schema.json`.

Os orçamentos dos presets são pontos de partida conservadores, não requisitos das engines: ajuste-os ao projeto.

## 11. Preparação assistida (opt-in)

**Preview Preparation (Dry Run)** lista o que cada passo faria sem tocar na cena; **Prepare Assets...** aplica os passos escolhidos (`merge_by_distance`, `remove_loose`, `recalc_normals`, `remove_empty_slots`, `smooth_by_angle`, `origin_to_geometry`, `ground_z0`, `apply_transforms`) e **Undo Preparation** restaura os backups da sessão. Nada disso roda durante a validação.

## 12. Relatório HTML

O relatório é um único arquivo HTML sem recursos externos (resumo do asset, issues por severidade, BOM de materiais/texturas, malhas e arquivos com SHA-256). Pode ser gerado também de um manifesto existente:

```bash
python -m catalog_anchor.core.report_html --help
```

## 13. Integrações opt-in, MCP e otimização

- **Kitsu/Zou:** `python -m catalog_anchor.integrations.kitsu manifesto.catalog.json --task-id <uuid>` mostra o plano (dry-run); `--publish` envia. Credenciais vêm de variáveis de ambiente e nunca vão ao manifesto ou ao log.
- **Webhook:** `python -m catalog_anchor.integrations.webhook --result r.json` (dry-run); `--send` envia (formatos `generic`, `slack`, `discord`; HMAC opcional).
- **Servidor MCP:** `python tools/mcp_server.py --workspace <pasta>`; ferramentas tipadas (`validate_manifest`, `summarize_report`, `list_profiles`, `export_headless`) sobre stdio, sem execução arbitrária. A skill para agentes está em `skills/catalog-anchor/SKILL.md`.
- **gltfpack (opcional):** `python tools/optimize_glb.py exports/ --profile web` (compressão meshopt/KTX2 com executável externo; o original é preservado e `--restore` o devolve). Sem o executável a etapa é ignorada ou reportada como indisponível.

Essas integrações usam rede somente quando a opção explícita é passada; a permissão `network` está declarada no manifesto da extensão.

## 14. Funções somente como API Python

Exportar a partir de cópias temporárias (`application/temp_copy_export.py`) e o escopo avançado por tag/Collection/propriedade (`core/scope.py`) ainda não têm botão no painel nem flag na CLI headless; use-os a partir de scripts Python dentro do Blender.

O snapshot pré-export do `.blend` (`application/pre_export_snapshot.py`) é opcional e fica desligado por padrão. No painel de exportação, escolha em "Pre-export Snapshot" entre Off, Version (`_vNNN`), Timestamp ou Deduplicated store. Na CLI headless, use `--pre-export-snapshot version|timestamp|store`. O snapshot exige que o `.blend` esteja salvo; o hash fica registrado em `artifacts.pre_export_snapshot` do manifesto.

## 15. Exportar a partir de cópia temporária

Operador **Export From Temporary Copy** (catalog_anchor.export_temp_copy): exporta a seleção a partir de cópias temporárias, sem alterar a cena original. Seleção, modo de edição e nomes são restaurados ao final, mesmo em erro. Use-o quando a exportação exigir transformações (pivôs, aplicação de transformações) que não devem afetar os objetos originais.
## 16. Índice completo de operadores

| Identificador (l_idname) | Rótulo na UI | Módulo |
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
