# Catalog Anchor — Blender Asset Pipeline

**Versão: 1.2.0** · **Extensão Blender** · **Licença MIT preservada**

Catalog Anchor é uma extensão Python para Blender que prepara assets 3D para exportação com preflight, convenções de nomenclatura, verificação de transforms, geometria, UVs, materiais e dependências, perfis de destino e manifestos JSON versionados. O escopo inclui Unreal Engine, Unity, Godot e Web, usando os operadores de exportação FBX e glTF/GLB do Blender.

O produto não é modelador, renderizador, engine de jogo, conversor universal de materiais nem validador normativo completo dos formatos de destino. A validação não modifica automaticamente a cena; os achados são reportados para decisão do artista/técnico.

> **Estado de release:** 1.2.0 amplia a arquitetura, os testes host e a rastreabilidade de pesquisa e recebe, em "Unreleased" no `CHANGELOG.md`, a aplicação do plano de desenvolvimento (configuração por projeto, presets, regras de geometria/dados, exportadores OBJ/USD/gltfpack, manifesto 3.1, integrações opt-in). O relatório `QUALITY_REPORT.json` registra exatamente quais verificações foram executadas e a contagem real de testes. A integração real com Blender e importadores de engines continua dependente dos executáveis externos; não é declarada aprovada sem execução. Itens que dependem de Blender, engines, rede ou ferramentas externas estão listados com honestidade em `LIMITATIONS.md` e `docs/IMPLEMENTATION_STATUS.md`.

## O que a versão 1.2.0 acrescenta

- Biblioteca de pesquisa integrada e auditada a partir do `Blender.rar` recebido, mantendo o RAR original e proveniência dos arquivos.
- Catálogo bibliográfico deduplicado: 74 ocorrências originais preservadas e 40 pares únicos título/URL; campos sem comprovação permanecem vazios.
- Auditoria de nomes divergentes, hashes de PDFs duplicados, documentos irrelevantes e fichas-template.
- Benchmark host reprodutível do núcleo: validação de `SceneFacts` e construção do manifesto, com warm-up, várias amostras, mediana, p95, throughput e contexto do ambiente.
- Especificação funcional concreta em `docs/SPEC.md` e decisões técnicas que separam evidência, requisito e implementação.

## Funcionalidades do add-on

- **Preflight:** nomes, transforms locais/mundiais, escala/rotação, geometria, UV layers, slots/materiais, texturas externas, visibilidade e Collections.
- **Regras por grupo (`core/rules_geometry.py`, `core/rules_data.py`):** UV (texel density, overlap, fora de [0,1], distorção opt-in), convexidade de colisão `UCX_`, razão/pivô/dimensões de LOD, modifiers e duplicatas vinculadas, shape keys, topologia com limite de custo, orçamentos (triângulos, materiais, textura, MB), CAD, nome objeto↔dados, Collections aninhadas, node groups não exportáveis em glTF e propriedades customizadas. Cada grupo pode ser ligado/desligado por configuração; os códigos são estáveis (`docs/CONVENCOES.md`).
- **Configuração e presets:** `catalog_anchor.toml` por projeto (schema em `catalog_anchor/schemas/`) e presets `character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product` e `mobile`, com precedência perfil < preset < projeto < UI/CLI (`python -m catalog_anchor.core.config --help`).
- **Presets de nomes:** convenções Unreal (`SM_`/`SK_`, colisões, LOD, materiais), Unity e Godot escolhidas com `rules.naming_preset`.
- **Topologia opcional:** contagem de arestas non-manifold e faces degeneradas via BMesh; a inspeção pode ser custosa em meshes densas e respeita um limite configurável.
- **Relações de assets:** resolução por convenção de colisões `UCX_`, `UBX_`, `USP_`, `UCP_`, LODs, sockets e rigs; `core/scope.py` resolve escopos avançados por tag/Collection/propriedade (API Python).
- **Snapshots:** DTOs Python puros com transforms, dimensões, contagens geométricas, modifiers, shape keys, materiais, nós, imagens, Collections, propriedades customizadas e parâmetros básicos da cena.
- **Perfis:** Unreal, Unity, Godot, Web, `mobile` e `web_product` (orçamentos de referência; no painel os dois últimos entram pelos presets de mesmo nome, e como `--target` na CLI headless); opções de eixos para FBX separadas da convenção glTF.
- **Exportação:** registro de exportadores — FBX, glTF/GLB, OBJ/MTL, USD/USDA/USDC/USDZ e glTF + `gltfpack` externo opcional — exigindo status de sucesso e verificação estrutural local do artefato; sem arquivos placeholder.
- **Materiais:** relatório PBR no manifesto (`constant` × `not_evaluated`) e sidecar JSON por engine (Unreal/Unity/Godot), sem avaliar o grafo de nós.
- **Preparação assistida (opt-in):** merge by distance, normais, origem, apply transforms etc. com dry-run, preview e undo; nunca roda na validação.
- **Animação opt-in:** desligada por padrão.
- **Batch por Collection:** exportação isolada, nomes de saída seguros e relatório por unidade (sequencial; sem cancelamento/retry).
- **Publicação controlada:** staging, SHA-256, caminhos confinados, sobrescrita opt-in e rollback de falhas durante commit.
- **Manifesto v3.1:** JSON Schema Draft 2020-12, metadados de assets/saídas, `custom_props`, `materials`, hash/versão do `.blend`, campos de verificação externa e migrações conhecidas v1 → v2 → v3 → v3.1.
- **Relatório HTML:** documento autônomo (BOM de materiais/texturas, issues, hashes) gerado do manifesto, em pt_BR ou en_US.
- **Integrações opt-in:** publicação no Kitsu/Zou e webhook (dry-run por padrão; permissão `network` declarada) e servidor MCP tipado sobre stdio.
- **Ferramentas:** exportação headless, quality gate, `check_release`, SBOM, repositório de extensões, Khronos Validator opcional, otimização `gltfpack` opcional, benchmark de host e empacotadores.
- **Biblioteca sem botão na UI:** exportar de cópias temporárias e legendas SRT/JSON estão disponíveis como API Python (ver `LIMITATIONS.md`). O snapshot pré-export (`_vNNN`, timestamp ou store deduplicado) é opt-in no painel e na CLI (`--pre-export-snapshot`).
- **Showcase de vídeo (F7):** `tools/showcase.py` gera o preset 720×1280 / 30 fps (H.264 + AAC) com o FFmpeg embutido no Blender, revelações clay e wireframe, par de 8 s por asset, template de passo e cenas de estresse; ver `docs/showcase/README.md`.

## Formatos e destinos

| Perfil | Padrão | Formatos | Nota |
|---|---|---|---|
| Unreal Engine | FBX | FBX | Importação e convenções UCX/LOD/socket precisam de validação no projeto Unreal alvo. |
| Unity | FBX | FBX, GLB, glTF | GLB/glTF requer importador adequado instalado no projeto Unity. |
| Godot | GLB | GLB, glTF | glTF usa Y-up e +Z-forward; confirme transformação/importação na versão-alvo. |
| Web | GLB | GLB, glTF | O runtime precisa suportar extensões declaradas e referências de recursos. |
| Mobile | GLB | GLB, glTF, FBX | Orçamento conservador (15 mil triângulos, 3 materiais, texturas de 1024 px, 8 MB). |
| Web produto (`web_product`) | GLB | GLB | GLB leve para visualizador de produto; compressão `gltfpack` é externa e opcional. |

Exportadores do registro (`exporter` no operador, `--exporter` na CLI): `fbx`, `gltf`, `obj`, `usd` e `gltfpack`. OBJ e USD usam os operadores oficiais do Blender e só têm verificação estrutural local.

O add-on não instala importadores/plugins nas engines. A validação estrutural local não garante importação ou aparência idêntica no runtime final.

## Instalação

1. Use `release/catalog_anchor-1.2.0-extension.zip` (confira o SHA-256 em `release/SHA256SUMS.txt`).
2. No Blender, abra Preferences e use **Install from Disk** (ou o fluxo correspondente à versão instalada).
3. Ative **Catalog Anchor**.
4. No Viewport 3D, pressione `N` e abra a aba **Catalog**.

O wheel em `release/` é uma distribuição Python opcional; **não substitui o ZIP instalável da extensão Blender**.

## Fluxo recomendado

1. Organize cada unidade exportável em uma Collection de primeiro nível.
2. Aplique as convenções documentadas em `docs/CONVENCOES.md`.
3. Prepare UVs, materiais e imagens; empacote ou disponibilize as texturas referenciadas.
4. Opcional: gere um `catalog_anchor.toml` ao lado do `.blend` (`python -m catalog_anchor.core.config init <pasta-do-projeto>`) e/ou escolha um preset no diálogo; detalhes em `docs/GUIA_DE_USO.md`.
5. Execute **Validate Scene**.
6. Exporte a seleção ou use **Batch Export Collections**.
7. Confira o asset, os arquivos auxiliares, o manifesto `.catalog.json` e o relatório HTML.
8. Valide GLB/glTF com o Khronos Validator e importe o asset em um projeto de engine de teste antes de liberar.

## Git e GitHub

O repositório inclui `.github/` com CI host, Dependabot e modelos de contribuição. O `.git/` desta entrega é um repositório local recém-inicializado; o RAR de origem não continha o histórico Git original, portanto commits e remotes antigos não puderam ser recuperados. Consulte `docs/GIT_E_GITHUB.md`.

## Desenvolvimento e verificação

Instale dependências de desenvolvimento:

```bash
python -m pip install -e ".[dev]"
```

Testes host e porta de qualidade:

```bash
python -m pytest -q
python tools/quality_gate.py
```

O gate grava `QUALITY_REPORT.json` (com a contagem real de testes) e confere versão, frescor e auditoria dos artefatos de `release/`, SBOM e índice do repositório de extensões. Sem `pytest` instalado use `--test-command` com um runner compatível; ferramentas ausentes aparecem como `not_available`, nunca como aprovadas.

Benchmark do núcleo, sem Blender:

```bash
python tools/benchmark_core.py --objects 100,1000,5000 --runs 5 --warmup 1 --target godot
```

Esse benchmark mede somente a validação de snapshots sintéticos e a construção do manifesto. Não mede BMesh, bpy, serialização, engines, renderização ou energia. Consulte `benchmarks/README.md`.

Catálogo bibliográfico e auditoria do acervo de pesquisa:

```bash
python tools/build_research_catalog.py
python tools/audit_research_archive.py --help   # identidade por hash/metadados dos arquivos do .rar/.zip, sem extrair para disco
```

Validação/build oficial da extensão e suítes reais (Blender instalado):

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
```

Validação de arquivos glTF/GLB reais:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation
```

Empacotamento e release (offline, reprodutível; `SOURCE_DATE_EPOCH` fixa as datas):

```bash
python tools/pack_extension.py --output release/catalog_anchor-1.2.0-extension.zip
python tools/build_wheel.py --output-dir release
python tools/check_release.py release            # auditoria de pacote, binários, permissões e SHA256SUMS
python tools/sbom.py --help                      # SBOM CycloneDX 1.5
python tools/build_extension_repo.py --help      # index.json para GitHub Pages
python tools/package_project.py --include-git --output ../Catalog-Anchor-1.2.0-COM-GIT-E-GITHUB.zip
```

Exportação headless, otimização opcional e agentes:

```bash
blender --background cena.blend --python tools/run_headless_export.py -- --target godot --output-dir //exports --preset mobile
python tools/optimize_glb.py exports/ --profile web         # gltfpack externo opcional
python tools/mcp_server.py --help                           # servidor MCP tipado (stdio); skill em skills/catalog-anchor/
python -m catalog_anchor.integrations.kitsu --help          # opt-in, dry-run por padrão
python -m catalog_anchor.integrations.webhook --help        # opt-in, dry-run por padrão
python -B -m catalog_anchor.i18n --check                    # catálogo pt_BR/en_US completo
```

## Estrutura do projeto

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

## Pesquisa integrada

O material recebido em `Blender.rar` não era um corpus de 1.000 trabalhos independentes sobre Blender. A auditoria encontrou 74 ocorrências bibliográficas (40 pares únicos), 11 PDFs binariamente idênticos com conteúdo de um relatório Green Software Lab, dois tomos idênticos sobre modelagem de fluxo de tráfego e dez fichas metodológicas-template. O único PDF com conteúdo diretamente sobre Blender é um estudo histórico de 2015 sobre Cycles/MIC. Consulte `research/SOURCE_AUDIT.md` antes de reutilizar qualquer referência.

A pesquisa foi aplicada somente onde sustenta uma decisão: benchmark repetível, foco em profiling e otimização medida, preservação da arquitetura desacoplada e catálogo bibliográfico com proveniência. Estudos sobre design de jogos, UX, educação e geração procedural permanecem referências indiretas, não novos requisitos do add-on.

## Especificação, suporte e limites

- Contratos funcionais: `docs/SPEC.md`.
- Arquitetura: `docs/ARQUITETURA.md`.
- Uso, configuração e presets: `docs/GUIA_DE_USO.md`; convenções e códigos de issue: `docs/CONVENCOES.md`.
- Matriz de implementação e plano: `docs/IMPLEMENTATION_STATUS.md`, `docs/PLANO_STATUS.md`; testes e gates: `docs/TESTES_E_QUALIDADE.md`.
- Decisões: `docs/DECISOES_TECNICAS.md`.
- Inventário e rastreabilidade da pesquisa: `research/`.
- Estado real das verificações: `QUALITY_REPORT.json` e `LIMITATIONS.md`.

A licença MIT foi preservada; nenhuma licença do material bibliográfico foi alterada. O PDF Cycles foi incluído porque a capa do exemplar fornecido declara CC BY 4.0. O RAR original foi preservado sem alterar seu conteúdo.
