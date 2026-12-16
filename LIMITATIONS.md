# Estado de verificação, limites e compatibilidade — Catalog Anchor 1.2.0

Este arquivo diferencia código implementado, testes realmente executados e integração que depende de ferramentas externas. Nenhum software complexo pode ser honestamente prometido como absolutamente livre de bugs ou limitações.

## Estado desta preparação

- Projeto: **1.2.0** (as mudanças posteriores à publicação de 1.2.0 estão em "Unreleased" no `CHANGELOG.md`; a versão não foi alterada).
- Testes host: a contagem real (aprovados/ignorados) fica no campo `host_tests` do `QUALITY_REPORT.json` gerado por `tools/quality_gate.py`; este arquivo não repete números que envelhecem. Os testes host usam `bpy` falso onde precisam do Blender e **não** substituem execução real.
- `QUALITY_REPORT.json` é regenerado pelas ferramentas do projeto; verificações `not_available` (ferramenta externa ausente) e `not_run` (não solicitada) **não** são aprovações.
- Os artefatos em `release/` (ZIP da extensão e wheel) são gerados offline por `tools/pack_extension.py` e `tools/build_wheel.py` (reprodutíveis, com SHA-256 em `release/SHA256SUMS.txt`). O gate confere que seu conteúdo é idêntico ao de `catalog_anchor/` (`release_freshness`), audita-os (`check_release`) e gera/valida SBOM e índice de repositório. Eles **não** foram construídos nem validados pela CLI oficial do Blender, não têm assinatura e o wheel não vem de `python -m build`.
- Benchmark host: mede somente validação de `SceneFacts` sintético e construção do manifesto; resultados ficam em `benchmarks/results/`.
- Catálogo de pesquisa: 74 ocorrências da fonte preservadas, 40 pares título/URL únicos; metadados não verificados não são inventados.
- Arquivo `Blender.rar`: cópia original preservada em `research/source_archive/` com SHA-256.
- Blender/Unreal/Unity/Godot: precisam estar instalados para executar as suítes de registro/exportação/importação; não presumir aprovados sem logs do ambiente-alvo. Neste ambiente de preparação o binário do Blender não está no `PATH`, então `blender_extension_cli`, `blender_integration_suite` e `blender_features_suite` aparecem como `not_available`.
- Khronos glTF Validator, `mypy` e `codespell` têm a disponibilidade registrada pelo gate no `QUALITY_REPORT.json`; `gltfpack`, `unrar`, GPG (assinatura OpenPGP em `check_release`) e `ruff` são detectados apenas pelas ferramentas que os usam e não são instalados pelo projeto.

## O que o código implementa

- Core Python independente de `bpy`, DTOs e validação determinística (`core/`).
- Coleta Blender (`adapters/blender/`): transforms, geometria, UV layers, materiais/Principled, Collections, modifiers, shape keys, propriedades customizadas, tags, duplicatas vinculadas, node groups; topologia profunda, métricas de UV e convexidade de colisão são opt-in.
- Regras com códigos estáveis em grupos configuráveis: nomes, transforms, geometria, UV (texel density, overlap, fora de [0,1], distorção opt-in), colisão (convexidade UCX), LOD (razão, monotonicidade, pivô, dimensões), modifiers, shape keys, topologia com limite de custo, orçamentos, CAD, materiais/node groups para glTF, Collections aninhadas, propriedades customizadas e presets de nomes Unreal/Unity/Godot.
- Configuração por projeto (`catalog_anchor.toml`) com schema, presets (`character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product`, `mobile`) e precedência perfil < preset < projeto < UI/CLI.
- Perfis Unreal, Unity, Godot, Web, `mobile` e `web_product`, com orçamentos de referência.
- Registro de exportadores: FBX, glTF/GLB, OBJ/MTL, USD/USDA/USDC/USDZ e a cadeia opcional glTF + `gltfpack` externo, todos com verificação estrutural local do arquivo gerado.
- Manifesto v3.1 (custom props, relatório de materiais PBR, hash/versão do `.blend`, verificações externas), JSON Schema, migrações v1 → v2 → v3 → v3.1 e sidecar de materiais por engine.
- Staging, paths confinados, sobrescrita opt-in, hashes e rollback durante a publicação; relatório HTML autônomo; i18n pt_BR/en_US.
- Preparação assistida opt-in com dry-run e undo (operadores Blender e `--prep-steps` headless somente em pré-visualização).
- Integrações opt-in e com dry-run por padrão: Kitsu/Zou e webhook (permissão `network` declarada no manifesto da extensão); servidor MCP tipado sobre stdio.
- Exportação por Collection, headless CLI, quality gate, `check_release`, SBOM CycloneDX, repositório de extensões (`index.json`), benchmark host e catálogos bibliográficos conservadores.

## Funções que existem como biblioteca, sem botão na UI nem flag na CLI

- `application/temp_copy_export.py` (exportar a partir de cópias temporárias com ajuste de pivô) e `core/scope.py` (escopo por tag/Collection/propriedade) são APIs Python testadas no host e exercitadas pela suíte `tests/blender/run_suite_features.py`; o painel e `run_headless_export.py` ainda não as acionam. O snapshot pré-export (`application/pre_export_snapshot.py`, `_vNNN`/timestamp/store deduplicado) já é opt-in no painel, nos operadores e na CLI (`--pre-export-snapshot`).
- `core/captions.py` (legendas SRT/JSON) é usado pelo `tools/showcase.py`, que as grava e as desenha como faixas de texto da VSE na API (`encode_sequence_mp4(captions=...)`); os comandos `reveal` e `pair` ainda não têm flag de legendas. O showcase roda dentro do Blender com `--`, não dentro da extensão instalada (ver `docs/showcase/README.md`).

## Limites que permanecem

1. **Blender real:** registro das classes, painel, operadores, disponibilidade e assinatura de operadores devem ser validados na versão-alvo com `tests/blender/run_suite.py` e `tests/blender/run_suite_features.py`. As regressões que a segunda suíte revelou no Blender estão cobertas por `host-tests/test_application_blender_regressions.py` com dublês; isso não é aprovação de release e os logs dessa execução não estão arquivados no repositório.
2. **FBX / OBJ / USD / engines:** arquivo presente e estrutura reconhecível não provam importação fiel no Unreal, Unity ou Godot. São necessários projetos de teste com versão/configuração documentada. Os presets de nomes seguem a documentação pública das engines e podem divergir de convenções de estúdio ou de versões futuras.
3. **glTF:** o preflight local cobre estrutura e recursos básicos, mas não toda a especificação. Execute o Khronos Validator (`tools/validate_gltf.py`) nos arquivos reais e importe no runtime final. `gltfpack` (Draco/meshopt/KTX2) é executável externo, nunca embutido: sem ele a etapa fica `not_available`.
4. **Godot / Unity / Web:** perfis são contratos de destino; plugins e importadores são responsabilidades do projeto consumidor.
5. **Geometria avançada:** texel density, overlap, limites de UV, convexidade de colisão, razão de LOD e orçamentos estão implementados, mas
   - as análises caras só ligam quando uma regra ativa as consome (UV: limite de UV no orçamento efetivo ou `uv_distortion_check`; convexidade: somente malhas `UCX_`) e são puladas acima de `max_uv_faces` (50 000 faces) / `max_convex_vertices` (2 000 vértices), ficando `null` e sem issue;
   - a precisão sobre assets reais depende do Blender e não foi medida contra um corpus;
   - **não** existem geração automática de UV2/lightmap, geração de LOD (decimate), atlas, bake, decomposição convexa nem avaliação perceptual de qualidade.
6. **Materiais:** valores constantes do Principled são coletados e mapeados para JSON por engine (`constant` × `not_evaluated`); o grafo de nós não é avaliado, nós procedurais e node groups são apenas sinalizados para glTF e não há expansão/bake automáticos. Conversão universal para shaders das engines não é garantida.
7. **Animação:** exportação é opt-in; NLA, actions, rigs complexos, constraints, shape keys animadas/in-between e retargeting exigem golden scenes e validação por engine (as regras apenas avisam sobre perdas conhecidas).
8. **Batch:** execução sequencial na thread do Blender; não há barra de progresso, cancelamento granular, retry, subprocesso com cópia da cena nem retomada após falha de processo. Falha de uma Collection não aborta as demais e o lote devolve estado parcial.
9. **Benchmark:** o comando de host não mede `bpy`, BMesh, exportação, renderização, GPU ou energia. Não use suas métricas como estimativas desses processos.
10. **Bibliografia:** 40 pares título/URL foram normalizados, mas só as fontes explicitamente indicadas em `research/evidence_sources.json` têm verificação adicional. A maior parte dos 40 registros permanece como lead bibliográfico, não evidência de requisito.
11. **Licença:** MIT original preservada. Uma extensão que importa `bpy` costuma ser tratada como derivada do Blender (GPL); a decisão de relicenciar ou declarar licença dupla (item P8-2 do plano) é do titular e **não foi tomada**. O código das referências GPL não foi copiado. A integração de conteúdo externo precisa observar sua própria licença.
12. **Integrações (Kitsu, webhook, MCP):** testadas apenas com servidores/transportes simulados no host; nenhum contato com um Kitsu, Slack ou Discord real foi feito. Rede só ocorre com a opção explícita (`--publish`/`--send`) e a permissão `network` fica declarada no manifesto. O servidor MCP usa somente stdio e ferramentas tipadas, sem execução arbitrária de código.
13. **Internacionalização:** apenas `pt_BR` e `en_US`; as demais línguas do plano (es, fr, de, ja, zh) não existem.
14. **Itens do plano ainda não implementados:** CI com Blender real, matriz de versões e importação golden em engines (F1), modal/subprocesso no batch (P4-1), marcação de materiais por frames (P4-7), assinatura de releases e submissão ao extensions.blender.org (P5-2, P5-3), transcrição automática dos vídeos de referência (P7-10: não há STT local neste ambiente; o adaptador `tools/showcase.py transcribe` está pronto e testado com um motor falso). Consulte `docs/PLANO_STATUS.md`.
15. **`tools/dev.py`:** utilitário genérico herdado (`test`/`build`/`package`); `build` gera um wheel por `pip wheel` e `package` zipa a árvore inteira. Para a extensão Blender e para o release use `tools/pack_extension.py`, `tools/build_wheel.py` e `tools/package_project.py`.

## Critério para declarar release validada

1. Executar `python -m pytest -q` e `python tools/quality_gate.py` (todas as verificações aplicáveis `passed`, nenhuma `failed`).
2. Executar a CLI oficial do Blender para validate/build (`python tools/blender_extension.py all --blender <binário>`).
3. Executar `tests/blender/run_suite.py` e `tests/blender/run_suite_features.py` em Blender real, em cada versão declarada (`python tools/quality_gate.py --with-blender` roda ambas e a CLI oficial).
4. Validar FBX/GLB reais; executar Khronos Validator para glTF/GLB.
5. Importar assets golden em cada engine declarada como validada.
6. Confirmar `release_freshness`, `release_audit`, SBOM e índice de repositório `passed` sobre os artefatos finais, `release/SHA256SUMS.txt` coerente e ausência de `__pycache__`/`*.pyc` na árvore e nos pacotes.
7. Guardar versões, OS, comandos, logs, hashes e amostras de saída.

O estado final deve ser lido em `QUALITY_REPORT.json`; verificações `not_run` ou `not_available` não são aprovadas.
