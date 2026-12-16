# Especificação funcional — Catalog Anchor 1.2.0

## 1. Objetivo e fronteiras

Catalog Anchor é uma extensão de preparação, auditoria e exportação de assets 3D no Blender. Não é um modelador, renderizador, engine de jogo, conversor universal de materiais nem validador normativo completo dos formatos de destino.

**Entrada:** cena Blender ou escopo de objetos/Collections, alvo, formato e opções de exportação.

**Saídas:** relatório de validação (JSON e HTML), arquivo FBX/glTF/GLB/OBJ/USD produzido pelos operadores Blender disponíveis, arquivos auxiliares necessários (MTL, texturas, sidecar de materiais) e manifesto sidecar JSON v3.1 com hashes e nível de verificação. Manifestos v1, v2 e v3 são migrados em memória, sem alterar o arquivo-fonte.

**Princípio de segurança:** a validação não modifica a cena. A exportação não deve afirmar sucesso quando o operador não retornar `FINISHED`, o arquivo primário não existir/estiver vazio, o conteúdo estrutural mínimo for inválido ou recursos auxiliares estiverem fora do staging.

## 2. Requisitos funcionais

| ID | Requisito | Comportamento esperado | Evidência/teste |
|---|---|---|---|
| CA-FR-001 | Capturar snapshot | Adaptador transforma dados relevantes de `bpy` em DTOs `SceneFacts` sem referências vivas do Blender no core | `tests/blender/run_suite.py`; host tests de DTOs |
| CA-FR-002 | Validar nomenclatura | Prefixos reconhecidos e nomes inválidos geram issues codificadas, sem renomear objetos | `host-tests/test_naming.py`, `test_rules.py` |
| CA-FR-003 | Validar cena/objeto | Examinar eixos, unidades, transforms, geometria, UVs, materiais, texturas e visibilidade quando os dados foram coletados | `host-tests/test_rules.py` |
| CA-FR-004 | Resolver dependências | Incluir somente colisões, LODs, sockets e rigs reconhecidos por convenção e opção explícita | `host-tests/test_dependencies.py` |
| CA-FR-005 | Aplicar perfil de destino | Selecionar formatos disponíveis e mapear eixos por formato sem confundir eixos da cena e do arquivo | `host-tests/test_layout.py`; testes de perfil |
| CA-FR-006 | Exportar FBX | Invocar o operador Blender FBX, exigir status de sucesso e verificar arquivo primário | `tests/blender/run_suite.py`; `host-tests/test_export_stubs.py` |
| CA-FR-007 | Exportar glTF/GLB | Invocar operador Blender glTF, verificar estrutura local, buffers e recursos referenciados | `host-tests/test_gltf_validation.py`; suíte Blender |
| CA-FR-008 | Publicar com segurança | Gerar em staging, confinar paths, obedecer política de sobrescrita e executar rollback no commit com falha | `host-tests/test_export_service.py`, `test_paths.py` |
| CA-FR-009 | Produzir manifesto | Gravar sidecar JSON v3.1 (v3 + `custom_props`, `materials`, hash/versão do `.blend`, campos de verificação externa), schema, opções, artifacts, tamanho/hash e nível de verificação explícito | `host-tests/test_manifest.py`, `test_manifest_v31.py`, `test_migrations.py` |
| CA-FR-010 | Exportar em lote | Exportar Collections como unidades isoladas e devolver resultados por unidade, incluindo falhas parciais | `host-tests/test_batch.py`; integração Blender |
| CA-FR-011 | Operar headless | Exportar arquivo `.blend` em modo background e emitir resultado JSON consumível por CI | `host-tests/test_headless_export_tool.py`; smoke Blender |
| CA-FR-012 | Benchmark do core | Medir validação e construção de manifesto sobre DTOs sintéticos, com warm-up e múltiplas amostras | `host-tests/test_benchmark_core.py` |
| CA-FR-013 | Preservar evidência bibliográfica | Manter dados originais, normalizar duplicatas sem inventar metadados e registrar método/estado de verificação | `host-tests/test_research_catalog.py` |
| CA-FR-014 | Resolver configuração | Combinar perfil < preset (`character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product`, `mobile`) < `catalog_anchor.toml` < overrides da UI/CLI, rejeitando chaves, grupos e limites inválidos com todos os problemas de uma vez | `host-tests/test_foundation_config.py`, `test_foundation_models.py`, `test_foundation_profiles.py` |
| CA-FR-015 | Validar geometria avançada | Regras estáveis de UV (texel density, overlap, fora de [0,1], distorção opt-in), convexidade de colisão `UCX_`, razão/pivô/dimensões de LOD, modifiers, shape keys, topologia com limite de custo, orçamentos e CAD; métrica ausente (`None`) nunca gera issue; análises caras ligam só quando uma regra ativa as consome | `host-tests/test_rules_geometry.py`, `test_collector_facts.py`, `test_audit_wiring.py` |
| CA-FR-016 | Validar dados e nomes | Nome objeto↔dados, Collections aninhadas, node groups/nós não exportáveis em glTF, propriedades customizadas e presets de nomes Unreal/Unity/Godot (`rules.naming_preset`) | `host-tests/test_rules_data.py`, `test_correctness_audit.py`, `test_audit_wiring.py` |
| CA-FR-017 | Exportar por registro de exportadores | `fbx`, `gltf`, `obj`, `usd` e `gltfpack` (externo, opcional) com extensões e opções validadas antes de chamar o Blender e verificação estrutural do resultado | `host-tests/test_exporter_registry.py`, `test_exporters_extra_obj.py`, `test_export_stubs.py` |
| CA-FR-018 | Reportar materiais | Bloco `materials` do manifesto (`constant` × `not_evaluated`, avisos por material) e sidecar JSON por engine, sem avaliar o grafo de nós | `host-tests/test_materials_report.py`, `test_materials_engines.py` |
| CA-FR-019 | Gerar relatório HTML | Documento autônomo, com CSP restritiva e texto escapado, a partir do manifesto e do relatório de validação | `host-tests/test_report_html_model.py`, `test_report_html_render.py`, `test_report_html_edge.py` |
| CA-FR-020 | Preparar assets de forma assistida | Cadeia opt-in com dry-run, preview e undo; cópias temporárias e snapshot pré-export como API; nunca invocada pela validação | `host-tests/test_application_ops.py`, `test_application_blender_regressions.py`; `tests/blender/run_suite_features.py` |
| CA-FR-021 | Integrar de forma opt-in | Kitsu/Zou e webhook em dry-run por padrão, sem segredos em log/manifesto/payload; servidor MCP somente stdio com ferramentas tipadas | `host-tests/test_security_hardening.py`, `test_correctness_audit.py`, `test_integration_ops.py` |
| CA-FR-022 | Internacionalizar a UI | Catálogo pt_BR/en_US completo para os textos de operadores e painel, com placeholders idênticos nos dois idiomas | `host-tests/test_i18n_catalog.py`, `test_i18n_blender.py` |
| CA-FR-023 | Auditar e empacotar releases | ZIP da extensão e wheel reprodutíveis com `presets/`, `schemas/` e `LICENSE`; versão única; `check_release`, SBOM CycloneDX e índice de repositório; frescor dos artefatos contra `catalog_anchor/` | `host-tests/test_release_consistency.py`, `test_release_tools_check.py`, `test_release_sbom_repo.py`, `test_release_packaging.py` |

## 3. Requisitos não funcionais

- **Separação:** `catalog_anchor/core/` não importa `bpy`.
- **Determinismo:** regras de validação devem produzir os mesmos códigos para os mesmos DTOs e perfil.
- **Não destrutivo:** validação não executa operações de correção nem muta objetos Blender.
- **Proveniência:** relatórios e manifestos distinguem dado coletado, dado desconhecido, validação estrutural local e validação externa.
- **Confinamento:** caminhos de saída ficam sob a pasta escolhida; arquivos externos referenciados não podem escapar do staging no momento de publicação.
- **Compatibilidade honesta:** declarar uma versão mínima no manifesto não equivale a certificar todas as versões posteriores.
- **Testabilidade:** núcleo host-testável, integração separada para Blender e importação por engine tratada como teste externo.
- **Manutenibilidade:** alterações em manifesto/schema exigem migração e fixtures correspondentes.

## 4. Estados de verificação

| Estado | Significado | Não significa |
|---|---|---|
| `prepared` | Manifesto criado antes de exportação efetiva | Arquivo exportado |
| `local_structural` | Arquivo passou nos checks estruturais internos do projeto | Conformidade normativa completa ou importação em engine |
| Khronos Validator aprovado | Ferramenta externa Khronos aceitou o glTF/GLB (`khronos_validated` no manifesto 3.1) | Importação correta no runtime final |
| Engine import test aprovado | Projeto de teste da engine importou e verificou o asset (`engine_import_verified`) | Ausência absoluta de bugs em outros projetos |

`khronos_validated` e `engine_import_verified` nascem `null` ("não executado") e só mudam por `apply_external_verification`; `null` nunca deve ser lido como aprovado.

## 5. Critérios de release

Uma release candidata deve passar por:

1. `python -m pytest -q` e `python tools/quality_gate.py` (`release_freshness`, `release_audit`, SBOM e índice do repositório sobre os artefatos finais).
2. Validação/build do manifesto de extensão pela CLI da versão Blender declarada.
3. `tests/blender/run_suite.py` e `tests/blender/run_suite_features.py` dentro do Blender, incluindo FBX, GLB, OBJ, USD, coleta, batch, cópias temporárias e preparação assistida.
4. Khronos glTF Validator em arquivos GLB/glTF efetivamente exportados.
5. Importação golden em cada engine declarada como validada, com versão/projeto documentados.
6. Verificação de hashes (`release/SHA256SUMS.txt`), conteúdo dos ZIPs e ausência de caches/artefatos temporários.

A release 1.2.0 desta preparação ainda não recebe certificação de runtime porque as ferramentas externas não estão disponíveis neste ambiente; consultar `LIMITATIONS.md` e `QUALITY_REPORT.json`.

## 6. Fora de escopo declarado

Modelagem automática, edição destrutiva de malhas fora da preparação assistida opt-in, bake, atlas, geração automática de UV2/LODs, decomposição convexa, avaliação do grafo de nós/conversão universal de shaders, renderização, geração procedural, assinatura de releases e instalação de plugins/importadores em engines não fazem parte do contrato atual.
