# Arquitetura do Catalog Anchor 1.2.0

## 1. Limites e princípios

Catalog Anchor é um add-on de preparação e exportação, não um modelador e não uma engine. A arquitetura separa os contratos de domínio do Blender para que regras, manifests, paths e transações possam ser testados em Python comum. O adaptador Blender coleta fatos; a aplicação coordena ações; os exportadores acionam operações Blender e validam resultados.

Princípios obrigatórios:

- **Core puro:** `catalog_anchor/core/` não importa `bpy`, não modifica cena e não executa operadores.
- **Facts, não referências vivas:** o núcleo recebe dataclasses serializáveis, não objetos Blender.
- **Sem correção destrutiva:** validar não aplica transforms, não altera UVs, não remove materiais e não edita malhas.
- **Falha explícita:** ausência de operador, retorno diferente de `FINISHED`, recurso ausente, cabeçalho inválido ou publicação falha nunca geram arquivo placeholder considerado válido.
- **Rastreabilidade:** cada export tem manifesto sidecar v3.1, opções, hashes e nível de verificação.
- **Escopo explícito:** dependências adicionais só são incluídas quando reconhecidas pela convenção e quando a opção está habilitada.
- **Runtime independente:** engines não são chamadas pelo add-on; importação é um teste externo do consumidor.

## 2. Mapa de módulos

### 2.1 `core/` — domínio independente de Blender

| Módulo | Responsabilidade |
|---|---|
| `models.py` | DTOs de objeto, UV, material, textura, Collection e cena; `Budget` e `RuleOptions` |
| `naming.py` / `naming_presets.py` | Prefixos e classificação de assets (convenção nativa) e presets Unreal/Unity/Godot |
| `rules.py` | Validação determinística, relações e mensagens com códigos estáveis; carrega os módulos de regras abaixo |
| `rules_geometry.py` | Grupos `uv`, `collision`, `lod`, `modifiers`, `shape_keys`, `topology`, `budget`, `cad` |
| `rules_data.py` | Grupos `naming` (nome objeto↔dados e preset de nomes), `collections`, `materials`, `custom_props` |
| `uv_math.py` | Área, texel density, overlap (raster e exato), bounds/UDIM, ilhas e distorção em Python puro |
| `config.py` | `catalog_anchor.toml`, presets JSON, precedência de camadas, schema e CLI `python -m catalog_anchor.core.config` |
| `materials.py` | Relatório PBR (bloco `materials` do manifesto) e JSON sidecar por engine |
| `scope.py` | Escopo avançado por tag/Collection/propriedade/predicados registrados |
| `dependencies.py` | Resolução de colisões, LODs, sockets e rigs relacionados |
| `profiles.py` | Contrato declarativo de destino, formato, eixos, capacidades e orçamento (Unreal, Unity, Godot, Web, `mobile`, `web_product`) |
| `paths.py` | Sanitização de nomes, confinamento e nomes únicos |
| `report.py` / `results.py` | Issues, severidade, relatórios e estados de exportação |
| `report_html.py` | Relatório HTML autônomo a partir do manifesto (sem recursos externos) |
| `captions.py` | Legendas temporizadas SRT/JSON (sem consumidor ainda) |
| `manifest.py` | Construção e serialização do manifesto v3 e v3.1 (`build_export_manifest_v31`) |
| `migrations.py` | Migração explícita v1 → v2 → v3 → v3.1 |

### 2.2 `adapters/blender/`

`scene_collector.py` converte dados Blender em DTOs: transforms, dimensões, contagens de geometria, UV layers, materiais, Principled BSDF, referências a imagens, Collections, visibilidade, modifiers, shape keys, propriedades customizadas, tags, duplicatas vinculadas e node groups. As análises caras são opt-in via `CollectOptions`: `deep_topology` (BMesh), `uv_metrics` (texel density/overlap/bounds) e `convexity` (colisões `UCX_`). `collect_options_for_rules()` liga somente as que alguma regra ativa consome; operadores e `run_headless_export.py` usam esse caminho. `selection.py` gerencia a seleção temporária e restaura o estado prévio em `finally`. `bpy`/`bmesh` são injetáveis, o que permite testar o coletor com dublês.

A coleta não executa as regras de qualidade nem corrige o projeto original.

### 2.3 `application/`

- `validation_service.py`: valida `SceneFacts` com um perfil escolhido e `RuleOptions` resolvidas.
- `integration.py`: cola entre UI/CLI e o serviço de exportação (`ExportSettings`, `resolve_settings`, `run_export`): resolve perfil < preset < projeto < overrides, exporta e grava o relatório HTML.
- `export_service.py`: preflight, exportador do registro ou injetável, staging, validação local, sidecar de materiais, manifesto 3.1 e commit/rollback.
- `batch_service.py`: executa cada unidade em separado, sanitiza basenames e agrega sucesso/erro/estado parcial.
- `material_sidecar.py`: grava `<base>.<engine>.materials.json`.
- `assisted_prep.py`: preparação assistida opt-in com dry-run, preview e undo (nunca chamada pela validação).
- `temp_copy_export.py`: exporta a partir de cópias numa coleção temporária, com pivôs configuráveis e limpeza em `finally` (API; sem botão na UI).
- `pre_export_snapshot.py`: snapshot `_vNNN`/timestamp do `.blend` com hash (API; sem botão na UI).

A injeção do exportador mantém o serviço testável fora do Blender e preserva callbacks customizados com assinaturas legadas, filtrando somente argumentos opcionais não aceitos pelo callable.

### 2.4 `exporters/`

- `registry.py`: registro de exportadores (`fbx`, `gltf`, `obj`, `usd`, `gltfpack`) com extensões, opções tipadas e `validate_file`; todos usam a assinatura de `export_fbx`.
- `fbx.py`: chama `bpy.ops.export_scene.fbx`, exige `FINISHED`, aceita cabeçalho FBX binário ou ASCII reconhecível, calcula SHA-256.
- `gltf.py`: chama `bpy.ops.export_scene.gltf`; valida magic/versão/tamanho/chunks GLB, JSON glTF 2.0, buffers, bufferViews, accessors e referências externas; rejeita URI que escapa do staging.
- `obj.py` / `usd.py`: `bpy.ops.wm.obj_export` e `bpy.ops.wm.usd_export` com validação estrutural sem Blender (OBJ/MTL, USDA/USDC/USDZ).
- `gltfpack.py`: pós-processamento opcional por executável externo (staging, troca atômica, backup do original); nunca embutido nem baixado.
- `manifest_writer.py`: JSON estrito (`allow_nan=False`), escrita temporária e substituição atômica.

### 2.5 `integrations/`, `operators/`, `ui/`, `i18n.py`

- `integrations/kitsu.py` e `integrations/webhook.py` são opt-in, em dry-run por padrão, e nunca são importados pelo `core/`; só falam com a rede com `--publish`/`--send`.
- `operators/` (`validate_scene`, `export_selection`, `export_collections`, `open_report`, `prepare_assets`, `undo_preparation`) e `ui/panel.py` (N-panel **Catalog**).
- `i18n.py`: catálogo pt_BR/en_US integrado a `bpy.app.translations`; `core/` não o importa.

A validação glTF interna é um preflight de segurança/integridade. O Khronos glTF Validator continua sendo a referência de conformidade completa do padrão.

## 3. Fluxo de validação

1. `resolve_settings()` resolve a configuração (perfil < preset < `catalog_anchor.toml` < overrides) em `RuleOptions`.
2. `collect_scene_facts(options=collect_options_for_rules(...))` obtém o snapshot da cena ou da seleção fornecida, com as análises caras que as regras ativas consomem.
3. `resolve_export_scope()` identifica dependências conhecidas, se permitido.
4. `validate_scene_facts()` aplica convenções, perfil, transforms, geometria, UVs, materiais, texturas e relações, e executa os módulos de `RULE_MODULES` (`rules_geometry`, `rules_data`); a falha de um módulo vira uma issue, não derruba a validação.
5. Issues são devolvidas sem modificar dados do Blender.
6. O operador salva um relatório JSON no Text datablock `CatalogAnchor_LastReport`.

Se a varredura BMesh for habilitada, o custo pode crescer com a densidade da malha. Por isso ela é opt-in.

## 4. Fluxo de exportação

1. Validar alvo, formato, nome-base e diretório.
2. Determinar exatamente os objetos no escopo e opcionalmente avisar se armatures estão incluídas sem export de animações.
3. Bloquear por erros quando `require_valid=True`.
4. Criar staging dentro do diretório de destino.
5. Chamar o exportador escolhido (FBX, glTF/GLB, OBJ, USD ou glTF + `gltfpack`) pelo registro.
6. Exigir status `FINISHED` e verificar o arquivo/recursos (e, opcionalmente, reexecutar o preflight glTF e o Khronos Validator).
7. Gravar o sidecar de materiais, se pedido, e calcular SHA-256 dos arquivos primários e auxiliares.
8. Criar manifesto v3.1 com opções efetivas, materiais, propriedades customizadas e nível `local_structural`.
9. Publicar os arquivos com política de sobrescrita e backups temporários.
10. Se o commit falhar, remover arquivos recém-publicados e restaurar backups.
11. Gravar o relatório HTML (se pedido), retornar `ExportResult` e manter o relatório da UI.

**Limite transacional:** o rollback cobre falhas de operação durante o commit. Ele não transforma o filesystem em transação durável contra perda de energia, corrupção física ou sistemas de arquivos remotos.

## 5. Escopo e Collections

A seleção de uma mesh-base pode incluir colisões por prefixo, níveis LOD que partilham a base e sockets parentados. Uma mesh parentada diretamente a uma armature pode trazer o rig para o escopo. Helpers sem relação conhecida não são adicionados automaticamente.

O batch percorre Collections de primeiro nível e descendentes, recolhe objetos de tipos suportados e exporta cada Collection isoladamente. Se um objeto pertence a múltiplas Collections, ele pode aparecer em mais de uma unidade; cabe ao projeto estruturar Collections conforme sua intenção de exportação.

## 6. Coordenadas e unidades

O snapshot informa eixos da cena Blender separadamente dos eixos do formato. Para FBX, os perfis usam suas opções `axis_forward`/`axis_up`. Para glTF, o arquivo segue o padrão glTF 2.0 (mão direita, Y-up, +Z-forward, metros). Não se deve inferir o eixo de frente do asset a partir do eixo da câmera ou assumir que o importador de uma engine preserve a orientação sem conversão.

## 7. Manifesto e compatibilidade

Manifesto atual: `catalog_anchor.export_manifest/v3.1` (`schema_version` 3). O schema descreve asset, destino, formato, opções, coordenadas do arquivo, meshes, colisões, sockets, helpers, materiais, texturas, Collections, cena e verificação; a revisão 3.1 acrescenta `custom_props`, o relatório de materiais PBR, hash/versão do `.blend` e os campos `khronos_validated`/`engine_import_verified` (nascem `null` = não executado). Campos que não existiam em versões antigas permanecem desconhecidos (`null`) após migração; valores não são reconstruídos por heurística.

Os schemas v2, v3 e v3.1 ficam em `catalog_anchor/schemas/`, junto do schema da configuração (`catalog-anchor-config-v1.schema.json`); os presets em `catalog_anchor/presets/*.json`. Tudo isso é empacotado no ZIP da extensão e no wheel. Novas alterações incompatíveis exigem bump de schema, JSON Schema e função de migração coberta por fixtures.

## 8. Interface e registro Blender

Os operadores estão em `operators/`; o N-panel em `ui/`. Os módulos com `bpy.props` não usam `from __future__ import annotations`, porque as factories de propriedades precisam ser avaliadas para registro RNA no Blender. O teste AST é uma proteção estática, não substitui o smoke test real de `register()`/`unregister()`.

## 9. Testabilidade

- `host-tests/`: domínio, regras, configuração, migrações, schema, paths, transações, exportadores, GLB/OBJ/USD parsing, coletor/operadores com `bpy` falso, i18n, segurança, ferramentas de release e estrutura da extensão.
- `tests/blender/run_suite.py`: registro real, criação de cena, coleta, export FBX/GLB e isolamento de batch.
- `tests/blender/run_suite_features.py`: coleta de fatos reais, regras, cópias temporárias, sidecar, preparação assistida, snapshot, exportadores FBX/glTF/OBJ/USD, manifesto 3.1 e operadores/painel.
- `tools/quality_gate.py`: sintaxe, schema, fixture/migração, metadados, frescor/auditoria/SBOM/índice dos artefatos de `release/` e suíte host; marca como `not_run`/`not_available` o que depender de Blender/Khronos/ferramentas ausentes.
- `tools/validate_gltf.py`: integração opcional com Khronos Validator.

A CI padrão cobre somente Python host. Uma matriz Blender/engines requer runners e ferramentas reais; não deve ser simulada como se fosse validação.

## 9.1 Ferramentas de release e agentes

`tools/pack_extension.py` (ZIP da extensão) e `tools/build_wheel.py` (wheel offline) produzem artefatos reprodutíveis; `tools/check_release.py` audita ZIP/wheel e confere `SHA256SUMS`; `tools/sbom.py` gera o SBOM CycloneDX 1.5; `tools/build_extension_repo.py` gera/verifica o `index.json`; `tools/optimize_glb.py` envolve o `gltfpack` externo; `tools/mcp_server.py` expõe `validate_manifest`, `summarize_report`, `list_profiles` e `export_headless` por stdio (sem execução arbitrária), com a skill em `skills/catalog-anchor/`. `tools/dev.py` é um atalho genérico herdado e não participa do release.


## 10. Medição de desempenho e evidência externa

`tools/benchmark_core.py` mede somente validação `SceneFacts` e construção de manifesto no host Python. Usa workload sintético, warm-up e amostras repetidas. O relatório conserva o ambiente e estatísticas min/mediana/p95/máximo. Ele não mede coleta `bpy`, BMesh, serialização, engines, GPU nem energia. Mudanças de performance devem primeiro ser perfiladas e comparadas no mesmo ambiente, sem inferir ganho a partir de fontes históricas incompatíveis.

O diretório `research/` mantém o RAR original, a origem bruta de referências, o catálogo deduplicado e a auditoria de qualidade do material. Fontes científicas só orientam uma decisão quando sua identidade e pertinência foram verificadas; ver `research/INTEGRATION_MAP.md`.
