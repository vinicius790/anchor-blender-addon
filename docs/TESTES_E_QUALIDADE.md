# Testes e qualidade

## Camadas de teste

| Camada | Ambiente | O que comprova | O que não comprova |
|---|---|---|---|
| Testes de host | Python do sistema | regras, DTOs, paths, manifestos, migrações, transações, parsers e contratos | registro RNA, contexto Blender ou operadores reais |
| Testes estáticos | Python/AST/compileall | sintaxe e invariantes arquiteturais verificáveis estaticamente | execução do código dentro do Blender |
| Testes Blender | Blender em modo background: `tests/blender/run_suite.py` (registro, coleta, FBX/GLB, batch) e `tests/blender/run_suite_features.py` (fatos reais, regras, cópias temporárias, sidecar, preparação assistida, snapshot, exportadores FBX/glTF/OBJ/USD, manifesto 3.1, operadores/painel) | registro de classes, coleta, seleção, operadores e geração real dos arquivos | importação final em todas as engines |
| Gates de release | Python do sistema, offline | versão única, frescor/auditoria/SBOM/índice dos artefatos de `release/`, reprodutibilidade do ZIP/wheel | assinatura, instalação por `pip` e validação pela CLI oficial do Blender |
| Khronos Validator | CLI Khronos | conformidade formal glTF/GLB coberta pela versão do validador | comportamento específico do importador de cada engine |
| Testes de engine | Unreal, Unity, Godot | importação e interpretação no projeto/versão configurados | comportamento em todo projeto ou configuração possível |

## Comandos

```bash
python -m pytest -q
python tools/quality_gate.py
python -m compileall -q catalog_anchor tools host-tests
```

Com Blender:

```bash
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
```

Sem `pytest` instalado a suíte host pode ser executada por um runner compatível (`python tools/quality_gate.py --test-command "<comando>"`); o relatório registra o comando e a contagem real (`host_tests`). Rodar Python sem `-B` cria `__pycache__` na árvore: apague-os antes de empacotar (o ZIP/wheel já os excluem e `check_release` os reprova).

Com Khronos Validator instalado:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation --require
```

## Verificações do gate

`python_compileall`, `manifest_schema_and_migration` (schemas, migrações, fixtures e presets), `research_catalog_integrity`, `host_benchmark_smoke`, `version_metadata_consistency`, `manifest_descriptions`, `license_consistency`, `duplicate_declarations`, `release_freshness` (artefatos idênticos a `catalog_anchor/`), `release_audit` (`check_release`), `sbom_cyclonedx`, `extension_repository_index`, `host_tests`, `blender_extension_cli`, `blender_integration_suite`, `blender_features_suite`, `khronos_gltf_validator`, `mypy_optional` e `spelling_optional`.

## Interpretação do relatório

`QUALITY_REPORT.json` contém status por verificação:

- `passed`: comando/teste efetivamente executado e aprovado;
- `failed`: executado e reprovado;
- `skipped`: omitido por opção (`--skip-tests`);
- `not_run`: etapa não solicitada ou sem artefato (por exemplo, sem `.zip` em `release/`);
- `not_available`: ferramenta externa ausente neste ambiente (Blender, Khronos Validator, `mypy`, `codespell`); não instalada pelo projeto;
- `available`: ferramenta detectada, mas não significa que um arquivo foi validado.

O estado `passed_with_external_checks_pending` significa que a porta host não encontrou falhas, mas uma ou mais verificações externas ainda não foram executadas. Não equivale a uma certificação de release de produção.

## Cobertura por área (host-tests)

Os testes ficam em `host-tests/` e seguem as áreas do código: fundação e modelos (`test_foundation_*`), regras (`test_rules*.py`, `test_scope_resolve.py`), coletor e operadores com `bpy` falso (`test_collector_facts.py`, `test_blender_compat_*.py`, `test_integration_ops.py`), aplicação e exportadores (`test_application_ops.py`, `test_export_*.py`, `test_exporter*.py`, `test_gltf_validation.py`), materiais (`test_materials_*.py`), manifesto (`test_manifest*.py`, `test_migrations.py`), relatório HTML (`test_report_html_*.py`), i18n (`test_i18n_*.py`), segurança (`test_security_hardening*.py`, `test_correctness_audit.py`), release (`test_release_*.py`) e pesquisa (`test_research_*.py`). `test_audit_wiring.py` garante que opções configuráveis (`naming_preset`, métricas de UV, convexidade) chegam à validação pela UI/CLI; `test_docs_consistency.py` confere versões, caminhos citados e a cobertura documental de presets, exportadores, operadores e ferramentas. Módulos sem arquivo de teste dedicado são cobertos apenas indiretamente e isso deve ser tratado como risco, não como aprovação.

## Evidências que devem acompanhar uma release de produção

Guarde logs brutos, versão exata do Blender e das engines, sistema operacional, comandos usados, `.blend` de teste, FBX/GLB resultantes, relatório Khronos, capturas/relatórios de importação e SHA-256 de todos os artefatos.
