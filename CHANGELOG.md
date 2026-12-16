# Changelog

## Unreleased — aplicação do PLANO_DESENVOLVIMENTO_CATALOG_ANCHOR (versão mantida em 1.2.0)
- Verificação Blender 5.3.1 (P1-3, P1-6 a P1-8, P1-12): CLI `extension validate/build` e as suítes de intercâmbio, opções de exportação e LOD/material passam no Blender real; `test_blender_locator` deixa de depender do separador de caminho do Windows.
- Segurança, licença e pesquisa (P0-5, P5-2, P8-1, P8-4, P8-5, P9-1 a P9-4): matriz `docs/LICENCAS_TERCEIROS.md`, documentos `docs/SEGURANCA_*.md`, sondagem de `.blend` malformado em subprocesso com timeout (suíte real no Blender 5.3.1), cenários de benchmark do artigo Cycles/MIC e verificação de referências (2 de 40 em registro primário).
- Integrações e distribuição: Asset Browser e catálogos (P6-2), validação local de assets importados de IA/geração (P6-5, MCP `validate_imported_assets`), menu radial sem ligação ainda (P6-7), decisão áudio/VSE fora do core (P6-6), wheel offline (P5-4) e `tools/changelog_assist.py` (P5-5); ver `docs/INTEGRACOES.md`.
- Asset Browser (P6-2): CLI headless `python -m catalog_anchor.integrations.asset_browser` mostra o plano ou grava `blender_assets.cats.txt` sem Blender, e aceita manifestos e catálogos com BOM UTF-8 (testes `host-tests/test_p62_asset_browser_cli.py`).
- Distribuição: wheel offline (P5-4) verificado com `pip --no-index` em venv temporária; `locales/*.json` ainda fora do `package-data` do `pyproject.toml`, então o wheel não os inclui.
- Núcleo: config por projeto (`catalog_anchor.toml`) e presets, orçamentos por perfil, perfis mobile/web_product, regras de geometria e dados (`rules_geometry`, `rules_data`), materiais, escopo avançado, presets de nomenclatura, matemática de UV, legendas e relatório HTML.
- Manifesto 3.1 (custom_props, materials, verificações externas, hash/versão do .blend) com migração v3→v3.1; registro de exportadores (FBX, glTF, OBJ, USD, gltfpack externo opcional).
- Aplicação: exportação por cópias temporárias, sidecar de materiais, preparação assistida com dry-run/undo, snapshot pré-export, integração headless com `--preset/--config/--exporter`.
- Integrações opcionais (Kitsu, webhook), i18n, ferramentas de release e auditoria do acervo de pesquisa.
- Verificação Blender (P1-1 a P1-12): `tools/quality_gate.py` localiza o Blender por `BLENDER_EXE`/PATH/Steam e executa CLI e suítes; novas suítes `run_suite_interchange.py` (import golden, round-trip, cena animada) e `run_suite_export_options.py` (RNA dos operadores); matriz de CI 4.2/4.5/5.3.1, `docs/EXPORT_OPTIONS_MATRIX.md`, `ROADMAP.md`, `CODEOWNERS` com placeholder e checklists de engine.
- Showcase e mídia (P4-5, P4-8 a P4-11, P7-1 a P7-8, P7-10 e P7-11): snapshot pré-export opt-in, relatório PDF puro Python, prévias técnicas ortográficas, fixture de animação, turntable em PNG e `tools/showcase.py` (preset 720×1280/30 fps H.264+AAC, revelações, pares de 8 s, cenas de estresse); STT local não foi executado, só o adaptador com teste fake; ver `docs/showcase/README.md`.
- Itens bloqueados/pendentes: ver `docs/PLANO_STATUS.md`.
- Auditoria de consistência (docs/release/testes):
  - `rules.naming_preset` (presets de nomes Unreal/Unity/Godot) era aceito pela configuração mas nenhuma regra o consumia; agora o grupo `naming` aplica `check_names` (`NAMING_*`).
  - Métricas de UV e convexidade de colisão nunca eram coletadas pela UI/CLI; `collect_options_for_rules()` passa a ligá-las quando uma regra ativa as consome (limites de UV no orçamento, `uv_distortion_check`, colisões `UCX_`) nos operadores de validação/exportação e em `run_headless_export.py`.
  - Preset `mobile`: a descrição prometia "gerar LODs", o que o add-on não faz; texto corrigido.
  - `tools/quality_gate.py` passa a executar também `tests/blender/run_suite_features.py` (`blender_features_suite`).
  - `LIMITATIONS.md`, `README.md`, `docs/` (status, plano, spec, arquitetura, guia de uso, convenções, testes, tecnologias, ADR-010 a ADR-015), `skills/`, `release/README.md` e `tests/blender/README.md` atualizados para o código real: presets, configuração, exportadores OBJ/USD/gltfpack, manifesto 3.1, integrações opt-in e o que continua exigindo Blender/engines/ferramentas externas.
  - Novos testes: `test_audit_wiring.py`, `test_release_sbom_repo.py` (SBOM, índice do repositório e portas de release do gate) e `test_docs_consistency.py`.
  - `release/` (ZIP, wheel, `SHA256SUMS.txt`) e `QUALITY_REPORT.json` regenerados pelas ferramentas do projeto, offline; verificações que exigem Blender/Khronos/`mypy`/`codespell` ficam `not_available`.
- Compatibilidade Blender 4.2–5.x (verificada no 5.3): undo da preparação restaura quaternion/axis-angle e recusa objetos ocultos/bloqueados em vez de "aplicar" sem efeito; `confirm_apply`/`Deep Topology Scan` deixam de ser lembrados entre cliques (`SKIP_SAVE`); lote por Collection ignora (e registra) objetos de Collections excluídas do View Layer; convexidade de UCX não é julgada pela malha base quando há modificadores ativos; FBX/glTF desabilitados nas preferências geram mensagem acionável; os módulos de regras carregam sob `bl_ext.<repositório>.catalog_anchor` (instalada como extensão, toda validação/exportação falhava com `ModuleNotFoundError: catalog_anchor`).
- Plano P2-4/P2-10/P3-5/P3-6: geração de LOD opt-in por decimação de cópias (`application/lod_generation.py`, dry-run/undo), fluxo mobile analisar→LOD→exportar (`application/lod_mobile_flow.py`), expansão assistida de node groups para glTF (`application/material_expand.py`, dry-run/undo) e tabela versionada de convenções por engine (`ENGINE_VERSION_PROFILES` em `core/profiles.py`); testes host novos e `tests/blender/run_suite_lod_material.py` verificado no Blender 5.3.1.
- Lote e relatório (P4-1, P4-2, P4-3, P4-6, P4-7): lote com progresso modal, cancelamento e nova tentativa em subprocesso sobre cópia da cena, aviso ao fim por toast/som opt-in, relatório com "ir ao objeto", idiomas es/fr_FR/de_DE/ja_JP/zh_HANS e marcas visuais reversíveis de materiais; `tests/blender/run_suite_ux_batch.py` verificado no Blender 5.3.1 e `host-tests/test_ux_batch_host.py`.

## 1.2.0 — correção de empacotamento Git/GitHub
- Adicionado `.github/` com CI host em Python 3.11–3.14, Dependabot e templates de issues/pull requests.
- Inicializado `.git/` como repositório local novo, sem remote e sem histórico preexistente.
- Registrado em `docs/GIT_E_GITHUB.md` que `Projeto.rar` não continha `.git/` nem `.github/`; commits e workflows antigos não podiam ser recuperados.
- `tools/package_project.py` agora oferece `--include-git` para gerar um ZIP de transferência que preserve `.git/`; por padrão, mantém o comportamento de snapshot-fonte sem metadados Git.
- Acrescentados testes de empacotamento para `.github/` e inclusão opt-in de `.git/`.

## 1.2.0 — 2026-12-07

### Integração do acervo Blender.rar
- Preservado o RAR original com SHA-256 e cópias dos índices-fonte originais.
- Auditadas as 37 entradas; identificados 11 PDFs idênticos com conteúdo Green Software Lab, dois tomos idênticos sobre tráfego em grafos e um estudo real de 2015 sobre Blender Cycles.
- Normalizadas as 74 ocorrências bibliográficas em 40 pares únicos título/URL, mantendo as ocorrências originais e sem inventar autores, anos, veículos ou DOIs ausentes.
- Geradas saídas JSON, CSV, BibTeX e RIS; registros sem verificação permanecem explicitamente não verificados.
- Documentadas as limitações do acervo de 1.000 fichas, que repete somente 40 pares referência/URL em texto-modelo.
- Adicionado ao repositório o PDF Cycles com licença CC BY 4.0 indicada no próprio arquivo; não foram copiados códigos de terceiros.

### Engenharia e desempenho
- Adicionado `tools/benchmark_core.py` para medir separadamente validação host e construção do manifesto com workload determinístico, aquecimento e amostras repetidas.
- Incluído resultado baseline para 100, 1.000 e 5.000 objetos sintéticos, sem extrapolar os números para Blender, exportação, engines ou consumo energético.
- Reescrita a especificação funcional em `docs/SPEC.md`, substituindo conteúdo legado sem requisitos verificáveis.
- Acrescentados testes para integridade do catálogo, deduplicação, preservação de proveniência e execução do benchmark.
- Quality gate ampliado com verificações de proveniência do acervo e benchmark host.

### Compatibilidade e distribuição
- Versões do pacote Python, `bl_info`, manifesto de extensão e documentação alinhadas em 1.2.0.
- Licença MIT do projeto preservada.
- A validação oficial com Blender e a importação nas engines continuam dependentes dos programas externos e não são declaradas aprovadas nesta preparação.

## 1.1.0 — 2026-12-07

### Arquitetura e validação
- Evoluído o modelo de domínio com métricas de geometria, materiais, texturas, modifiers, shape keys, visibilidade e dados de cena.
- Expandida a validação de transforms, geometria, UVs, materiais, texturas, colisões, LODs e sockets.
- Adicionada resolução de escopo para incluir dependências reconhecidas e evitar exportar helpers arbitrários.
- Separados eixos do formato FBX e glTF; manifesto registra os eixos do arquivo em vez de inferi-los da cena Blender.
- Criado schema de manifesto v3 e migração explícita de v1/v2 sem fabricar dados ausentes.

### Exportação
- Endurecidos os wrappers FBX e glTF/GLB: exigem retorno `FINISHED`, arquivo real e validação estrutural local.
- Corrigido o retorno SHA-256 direto do exportador FBX para string hexadecimal.
- Adicionada opção opt-in de exportação de animações.
- Reforçada publicação com staging, hashes, preservação de recursos glTF em subpastas e rollback.
- Melhorada exportação por Collection com resolução de escopo e nomes de saída únicos.

### Blender, qualidade e documentação
- Removidas anotações adiadas dos módulos com `bpy.props`, para preservar o registro RNA das propriedades.
- Adicionados validador Khronos opcional, quality gate, gerador de cena demo e empacotador do repositório.
- Ampliada a suíte de host e atualizados guias, matriz de implementação e limitações verificadas.
- Licença MIT preservada.

### Não incluído na 1.1.0
- A validação em Blender/engines reais não foi executada neste ambiente.
- UV2 automático, bake, atlas, geração/decomposição de colisão, presets avançados, progresso/cancelamento de batch e CI com engines permaneciam fora do escopo implementado.

## 0.2.0 — versão intermediária de desenvolvimento
- Separação inicial entre core, serviços, adaptadores Blender, exportadores e perfis.
- Exportação e manifesto transacionais iniciados; validação real ainda não concluída.

## 0.1.0 — MVP original
- Validação inicial de cena, manifesto preliminar, interface e stubs de exportação.
