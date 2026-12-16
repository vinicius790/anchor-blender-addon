# Matriz de implementação — Catalog Anchor 1.2.0

Esta matriz descreve o estado do código nesta versão. **Implementado** significa que há implementação no repositório; **testado no host** significa que existe execução fora do Blender (com `bpy` falso quando necessário); **runtime pendente** significa que a API ou o formato precisa ser exercitado nas aplicações reais. O estado por item do plano de desenvolvimento está em `docs/PLANO_STATUS.md`.

| Área | Estado em 1.2.0 | Evidência principal | Limite remanescente |
|---|---|---|---|
| Núcleo independente de `bpy` | Implementado e testado no host | `catalog_anchor/core/`; teste arquitetural impede import de `bpy` | Cobertura de host não prova comportamento do runtime Blender |
| Nomenclatura | Implementada e testada | `core/naming.py`, `core/naming_presets.py` (Unreal/Unity/Godot via `rules.naming_preset`) | Convenções de estúdio podem exigir configuração adicional |
| Transformações | Implementadas no preflight | `core/rules.py`, `scene_collector.py` | Transform/origin final por engine requer fixture de integração |
| Geometria básica e orçamentos | Implementados | Contagens, dimensões e `core/rules_geometry.py` (grupo `budget`: triângulos, materiais, textura, MB) | Limites de projeto vêm de perfil/preset/`catalog_anchor.toml`; MB estima só a geometria |
| Topologia profunda | Implementada como opção Blender, com limite de custo | BMesh em `scene_collector.py`; `TOPOLOGY_*` | Não executada sem Blender; meshes grandes são puladas acima de `deep_topology_limit` |
| UVs | Implementados (métricas em `core/uv_math.py`) | Texel density, overlap, fora de [0,1], distorção opt-in; ligados quando alguma regra ativa os consome | Sem geração de UV2/lightmap; precisão em assets reais depende do Blender; puladas acima de 50 000 faces |
| Materiais | Parcial | Relatório PBR (`core/materials.py`), sidecar JSON por engine, `NODE_GROUP_NOT_EXPORTABLE` | Grafo de nós não é avaliado; sem expansão/bake nem conversão universal de shaders |
| Colisões | Relação nominal + convexidade `UCX_` | `COLLISION_*`, `is_convex` no coletor | Convexidade só para `UCX_` e malhas ≤ 2 000 vértices; não gera hulls nem verifica a importação na engine |
| LODs | Relação nominal + razão/pivô/dimensões | `LOD_*` | Não gera LOD nem avalia qualidade visual |
| Sockets/helpers | Implementados no snapshot/manifesto | `SOCKET_`, parent, helpers e scope resolver | Importação/hierarquia final na engine pendente |
| Escopo avançado | API implementada | `core/scope.py` (tag, Collection, propriedade, predicados) | Sem seletor na UI/CLI |
| Configuração e presets | Implementados e testados | `core/config.py`, `catalog_anchor.toml`, schema, 7 presets, CLI `python -m catalog_anchor.core.config` | Presets são pontos de partida, não requisitos de engine |
| Perfis por destino | Implementados | Unreal, Unity, Godot, Web, `mobile`, `web_product` | Não representam toda configuração específica de cada engine |
| Registro de exportadores | Implementado e testado no host | `exporters/registry.py`: `fbx`, `gltf`, `obj`, `usd`, `gltfpack` | Opções expostas são um subconjunto validado das do Blender |
| FBX | Wrapper real no código | `bpy.ops.export_scene.fbx`, `FINISHED`, cabeçalho e SHA-256 | Precisa executar Blender e testar round-trip/importação |
| glTF/GLB | Wrapper real + preflight estrutural | GLB header/chunks, JSON v2, buffer/image refs e path confinement | Não substitui Khronos Validator nem importação engine |
| OBJ/MTL e USD/USDZ | Wrappers reais + validação estrutural | `exporters/obj.py`, `exporters/usd.py` | Sem OpenUSD instalado; fidelidade/importação não verificadas |
| `gltfpack` (Draco/meshopt/KTX2) | Wrapper opcional implementado | `exporters/gltfpack.py`, `tools/optimize_glb.py` | Executável externo ausente neste ambiente (`not_available`); nunca embutido |
| Animações | Opção opt-in ligada aos operadores | `bake_anim` e `export_animations`; regras `animation` | NLA/actions/rigs/shape keys devem ser validados em cenas reais |
| Manifesto | v3.1 implementado | JSON Schema Draft 2020-12, `custom_props`, `materials`, hash/versão do `.blend`, hashes por arquivo | Evolução futura exige nova migração e versionamento explícito |
| Migração | v1 → v2 → v3 → v3.1 | `core/migrations.py` e testes | Só schemas conhecidos são aceitos; nenhum dado ausente é inventado |
| Exportação transacional | Implementada e testada no host | Staging, backup, rollback e paths confinados | Falhas físicas/power loss e filesystems especiais não foram testados |
| Exportação por cópias temporárias | API implementada | `application/temp_copy_export.py`; coberta por `host-tests` e `run_suite_features.py` | Sem botão na UI nem flag na CLI; execução real exige Blender |
| Snapshot pré-export | API implementada | `application/pre_export_snapshot.py` | Sem botão na UI nem flag na CLI |
| Preparação assistida | Implementada (opt-in, dry-run, undo) | `application/assisted_prep.py`, operadores `prepare_assets`/`undo_preparation` | Execução real exige Blender; `--prep-steps` headless só mostra a pré-visualização |
| Batch por Collection | Implementado | Operador + `batch_service.py` | Sequencial; sem progresso/cancelamento/retry; runtime Blender pendente |
| UI Blender e i18n | Código implementado | operadores, painel, `i18n.py` (pt_BR/en_US); teste AST para anotações `bpy.props` | Registro real, desenho e interação precisam de smoke test Blender; outros idiomas não existem |
| Relatório HTML | Implementado e testado | `core/report_html.py`, operador `open_report` | Sem PDF; sem lista navegável "ir ao objeto" |
| Integrações Kitsu / webhook | Implementadas, opt-in, dry-run por padrão | `integrations/kitsu.py`, `integrations/webhook.py` | Testadas só com servidores simulados; rede só com `--publish`/`--send` |
| Servidor MCP e skill | Implementados | `tools/mcp_server.py` (stdio, ferramentas tipadas), `skills/catalog-anchor/` | Protocolo testado no host; cliente real não exercitado |
| Headless export | Ferramenta implementada | `tools/run_headless_export.py` (`--preset`, `--config`, `--exporter`...) | Requer executável Blender e `.blend` real |
| Khronos Validator | CLI wrapper implementado | `tools/validate_gltf.py` | Ferramenta externa não veio embutida; precisa instalar e executar |
| Quality gate | Implementado | `tools/quality_gate.py`, `QUALITY_REPORT.json` | Verificações externas aparecem como `not_run`/`not_available` sem dependências |
| Pacote de extensão | Empacotador local implementado | `tools/pack_extension.py` (inclui `presets/`, `schemas/`, `LICENSE`; sem caches) | A CLI oficial Blender ainda precisa validar/build |
| Wheel | Construtor offline implementado | `tools/build_wheel.py` (mesmo conteúdo do ZIP + `package-data`) | Não substitui `python -m build` na CI |
| Auditoria de release / SBOM / repositório | Implementados | `tools/check_release.py`, `tools/sbom.py`, `tools/build_extension_repo.py` | Sem assinatura; sem publicação |
| Pacote reprodutível do projeto | Implementado | `tools/package_project.py`, checksum SHA-256 | Assinatura digital/publicação ainda não fazem parte do fluxo |
| Benchmark host | Implementado e testado | `tools/benchmark_core.py`; baseline em `benchmarks/results/` | Mede apenas validação DTO e manifesto; não mede `bpy`, render, GPU ou energia |
| Biblioteca científica | Integrada e auditada | `research/`; 74 ocorrências, 40 pares únicos, hashes/proveniência e geradores BibTeX/RIS | A maioria das referências continua não verificada; não são 1.000 estudos independentes |
| CI host | Configurada | `.github/workflows/ci.yml`: GitHub Actions Python 3.11–3.14, quality gate, build e empacotamento de extensão | CI sem Blender e sem engines; esses gates não são simulados |

## Matriz de execução efetivamente realizada

A execução final desta preparação é registrada por `tools/quality_gate.py` em `QUALITY_REPORT.json`: versão, timestamp, comando e contagem da suíte host, frescor/auditoria/SBOM/índice dos artefatos de `release/` e as ferramentas externas que não estavam disponíveis (`not_available`). Não copie resultados de uma execução antiga para um novo release: `release_freshness` reprova artefatos defasados.

## Critérios objetivos antes de declarar suporte de produção

- [ ] `python tools/quality_gate.py --with-blender --blender <binário>` sem falhas.
- [ ] `blender --background --factory-startup --python tests/blender/run_suite.py` em cada versão Blender suportada.
- [ ] `blender --background --factory-startup --python tests/blender/run_suite_features.py` em cada versão Blender suportada.
- [ ] `blender --command extension validate <diretório da extensão>` aprovado.
- [ ] GLB/GLTF aprovado pelo Khronos Validator com referências externas habilitadas.
- [ ] FBX e GLB importados e inspecionados nos projetos-alvo de Unreal, Unity e Godot.
- [ ] Cena de teste animada validada em cada formato que anuncie suporte a animação.
- [ ] CI guarda logs, versão exata dos executáveis, relatórios, arquivos gerados e SHA-256.
- [ ] Licença e canal de distribuição revistos pelos titulares (item P8-2 do plano).

A lista acima é deliberadamente uma porta de release, não uma alegação de que os testes foram feitos.
