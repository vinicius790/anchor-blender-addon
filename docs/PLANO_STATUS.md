# Status da aplicação do plano (`PLANO_DESENVOLVIMENTO_CATALOG_ANCHOR.md`)

Versão do projeto: **1.2.0** (as mudanças estão em "Unreleased" no `CHANGELOG.md`; o plano prevê 1.3.0 para o marco M1, decisão que cabe ao mantenedor).

Contagem de testes: não é repetida aqui para não envelhecer; a contagem real e a data da execução estão em `QUALITY_REPORT.json` (`host_tests`). A suíte host roda fora do Blender, com `bpy` falso onde necessário; 1 teste é ignorado de propósito (auditoria do `Blender.rar` real, opt-in via `CATALOG_ANCHOR_AUDIT_REAL_ARCHIVE=1`).

Legenda: **Impl.** = código + teste host; **Parcial** = existe parte do item (o que falta está dito); **Pendente** = não implementado; **Bloqueado** = depende de decisão/ação externa; **Ext.** = exige Blender real, engine, rede ou ferramenta externa que não existe neste ambiente (o código/ferramenta está pronto e fica `not_available` no gate).

## F0 — Baseline
- Impl.: P0-2 (`tools/quality_gate.py` regenera `QUALITY_REPORT.json`), P0-7 (licença, descrições do manifesto, duplicatas e, opcionais, `mypy`/`codespell` no gate).
- Impl.: P0-6 (`ROADMAP.md` aponta para `docs/PLANO_MESTRE_CATALOG_ANCHOR.md` e resume as pendências).
- Parcial: P0-1 (divergências registradas em `DECISOES_TECNICAS.md`; `PLANO_MESTRE` não foi relido em profundidade), P0-4 (`.github/` com CI, Dependabot, templates e `CODEOWNERS`; o `CODEOWNERS` usa o placeholder `@mantenedor` até o login GitHub real ser informado).
- Bloqueado: P0-3 (remote/branch protegida).
- Impl.: P0-5 (`.gitattributes` com LFS para binários grandes, `.gitignore` de `release/*.zip|whl`; migração documentada em `docs/GIT_E_GITHUB.md`; nenhum binário apagado, o remoto e a migração dependem do usuário).

## F1 — Runtime real
- Impl.: P1-1 (`.github/workflows/blender.yml`: matriz 4.2.0 LTS, 4.5.0 LTS e 5.3.1; a execução no GitHub não foi feita daqui), P1-2 (mesma matriz, checada por `blender_version_matrix` no gate), P1-3 (`tools/blender_extension.py` localiza o Blender por `--blender`, `BLENDER_EXE`, `PATH` e Steam/Blender Foundation; CLI `extension validate/build` e as suítes executadas no Blender 5.3.1), P1-6 (import golden Blender de FBX, glTF, OBJ e USD em `tests/blender/run_suite_interchange.py`: triângulos, materiais, escala e eixos; Godot, Unity e Unreal seguem em Ext.), P1-7 (round-trip de FBX, glTF, OBJ e USD em `tests/blender/run_suite_interchange.py`), P1-8 (cena animada por formato na mesma suíte; OBJ não guarda animação e USD não reimporta transformação de objeto), P1-9 (CI envia logs, versão do Blender, dump de opções e SHA-256 como artefatos), P1-10 (`.gitea/workflows/ci.yml`; não executado em Gitea), P1-11 (`tools/check_release.py`), P1-12 (`docs/EXPORT_OPTIONS_MATRIX.md`, gerada do RNA do Blender 5.3.1; 4.2 e 4.5 pendentes no CI).
- Parcial: P1-4 (suítes `tests/blender/run_suite.py`, `run_suite_features.py` e `run_suite_interchange.py`; sem reorganização em `tests/unit`), P1-5 (Khronos Validator opcional + campo `khronos_validated` no manifesto), P1-13 (fixtures determinísticas em `fixtures/` e `examples/`).
- Ext.: execução no CI do GitHub e do Gitea; import automático em Godot, Unity e Unreal; versões 4.2 e 4.5 do Blender no ambiente local (só 5.3.1 está instalado aqui).
- Lacunas registradas (não corrigidas por estarem em `catalog_anchor/exporters/registry.py`, fora desta etapa): `fbx.global_scale` e `obj.global_scale` declaram mínimo abaixo do `hard_min` do RNA (ver `fixtures/golden/export_options_known_gaps.json`).

## F2 — Qualidade de asset
- Impl.: P2-1, P2-2 (UV: texel density, overlap, distorção opt-in; ligados quando alguma regra ativa os consome), P2-3 (convexidade `UCX_`), P2-5 (`NAME_DATA_MISMATCH`, dry-run), P2-6, P2-7, P2-8, P2-9, P2-11, P2-12, P2-13, P2-14 (API e botão no painel: exportar a partir de cópia temporária), P2-15, P2-16 (operadores com dry-run/undo), P2-4 (geração de LOD opt-in por decimação de cópias, com dry-run/undo e nomes `_LODn`; API sem botão; verificada no Blender 5.3.1 por `tests/blender/run_suite_lod_material.py`), P2-10 (expansão assistida de node groups para glTF, com dry-run/undo; API sem botão; verificada no Blender 5.3.1).

## F3 — Formatos e perfis
- Impl.: P3-1 (registro de exportadores), P3-2 (OBJ/MTL e USD/USDZ, verificação estrutural), P3-4 (perfil + preset `web_product`), P3-7 (regra `CAD_SCALE`/`CAD_MESH_DENSITY`), P3-9 (manifesto 3.1 + migração), P3-10 (presets de nomes Unreal/Unity/Godot, ligados à validação por `rules.naming_preset`), P3-5 (fluxo analisar → LOD → exportar como API, sem botão; LODs só com opt-in), P3-6 (tabela versionada `ENGINE_VERSION_PROFILES` em `core/profiles.py` para Unreal 5.x, Unity 2022.3/6000.0 e Godot 4.x; convenções declaradas, não verificadas na engine), P3-8 (seletor de escopo no painel: pré-visualizar e exportar; API em `core/scope.py`).
- Parcial: P3-3 (`gltfpack` externo opcional; nunca executado aqui).

## F4 — UX, batch e operação
- Impl.: P4-4 (preparação assistida com preview e undo; nunca na validação), P4-1 (lote com progresso modal, cancelamento, nova tentativa e execução em subprocesso sobre cópia da cena; verificado no Blender 5.3.1 por `tests/blender/run_suite_ux_batch.py`), P4-2 (aviso ao fim do lote por toast e/ou som, opt-in; webhook opt-in já existente), P4-3 (relatório com lista navegável e "ir ao objeto"), P4-6 (es, fr_FR, de_DE, ja_JP e zh_HANS além de pt_BR/en_US, com teste de chaves faltantes), P4-7 (marcação visual reversível de materiais problemáticos por frames no Shader Editor).
- Impl.: P4-5 (snapshot pré-export opt-in no painel, operador e CLI `--pre-export-snapshot version|timestamp|store`; store deduplicado por SHA-256 com restauração verificada; testes host em `host-tests/test_pre_export_snapshot_store.py` e, no Blender 5.3.1, em `tests/blender/run_suite_showcase.py`), P4-8 (relatório PDF puro Python em `core/report_pdf.py`, com `--report-pdf` na CLI e a opção no painel; PDF base-14 sem compressão, verificado por xref; testes em `host-tests/test_report_pdf_bom.py`), P4-9 (prévias técnicas ortográficas em `application/preview_ortho.py`, rasterizador Z-buffer puro e PNG próprio, anexadas ao manifesto em `artifacts.previews`; testes host em `host-tests/test_preview_ortho_raster.py`; a cena do Blender não é alterada).
- Impl.: P4-10 (fixture de animação `fixtures/animation/casters_cart.blend` gerado por `build_casters_fixture.py`, com JSON de referência; suíte `tests/blender/run_suite_animation_fixture.py` confere a regeneração e os canais na exportação glTF no Blender 5.3.1).
- Impl.: P4-11 (turntable e close-ups em PNG por asset, pelo Blender real, em `application/turntable.py` e `tools/showcase.py turntable`; planejamento testado em `host-tests/test_turntable_plan.py`; verificado no Blender 5.3.1 por `tests/blender/run_suite_showcase.py`).

## F5 — Distribuição
- Impl.: P5-1 (`tools/build_extension_repo.py`), P5-6 (`check_release` no gate), P5-5 (`tools/changelog_assist.py`: SemVer e rascunho de CHANGELOG a partir de `Unreleased` e de commits).
- Impl.: P5-2 (`tools/sign_release.py`: SHA-256 e assinatura OpenPGP só com chave informada pelo usuário; documentado em `docs/SEGURANCA_RELEASE.md`; `sign`/`verify` não executados aqui, sem chave e sem GnuPG).
- Impl.: P5-4 (wheel offline por `tools/build_wheel.py` com `locales/*.json` no `package-data`; CLI em `docs/INTEGRACOES.md`).
- Bloqueado: P5-3 (submissão ao extensions.blender.org).

## F6 — Integrações
- Impl. (testadas com servidores simulados): P6-1 (Kitsu/Zou), P6-3 (servidor MCP tipado sobre stdio, sem `run_python`; ferramenta `validate_imported_assets`), P6-4 (`skills/catalog-anchor/`), P6-8 (webhook).
- Impl. (verificada no Blender 5.3.1): P6-2 (`integrations/asset_browser*.py`: marcas, catálogos `blender_assets.cats.txt`, miniaturas e biblioteca `.blend`; CLI headless para gerar o catálogo sem Blender), P6-5 (`integrations/imported_assets.py`: validação local de assets de IA/geração; nada é enviado).
- Impl.: P6-7 (`integrations/radial_menu.py` ligado a `register()`/`unregister()` em `catalog_anchor/__init__.py`; registro verificado no Blender 5.3.1).
- Decisão registrada: P6-6 (áudio/VSE fora do core; detalhes em `docs/INTEGRACOES.md`).

## F7 — Showcase, docs e mídia
- Impl.: P7-1 (`template`, `step-label` e `still` com o rótulo `Passo N – título`; o template foi gerado e verificado no Blender 5.3.1), P7-2 (revelação clay → render por WIPE em `reveal --mode clay` e no par), P7-3 (revelação wireframe por material de sobreposição no EEVEE; o Workbench não desenha wireframe no render), P7-4 (preset 720×1280, 30 fps, H.264 + AAC; `probe` confere o MP4 real), P7-5 (cartão final `end-card` em PNG 720×1280, resolução verificada no Blender; sem revisão visual do texto), P7-6 (`core/captions.py` com `tools/showcase.py captions` e faixas de texto da VSE verificadas no Blender), P7-7 (turntable e close-ups por asset), P7-8 (quatro cenas de estresse com sementes fixas e contadores em `docs/showcase/stress_catalog.json`), P7-11 (par de 8 s por asset: modelo branco e final, 240 quadros cada, H.264 + AAC, gerado de ponta a ponta no Blender 5.3.1 e conferido pelo `probe`).
- Parcial: P7-9 (README, guia de uso e instalação em inglês em `docs/en/`; os demais documentos seguem só em pt-BR).
- Ext./Parcial: P7-10 (`tools/showcase.py transcribe` é o adaptador para um motor local `whisper`, testado com motor falso; nenhum STT está instalado neste ambiente, então nenhum áudio nem vídeo de referência foi transcrito).

## F8 — Segurança, licença, privacidade
- Impl.: P8-3 (nenhum código das referências foi copiado), P8-6 (sem rede por padrão, permissão `network` declarada, segredos não vão ao manifesto), P8-7 (MCP somente stdio), P8-8 (`check_release`: binários, assinatura de conteúdo × extensão).
- Impl.: P8-1 (`docs/LICENCAS_TERCEIROS.md`: SPDX, família, compatibilidade e regra de não-cópia para os 60 compactados e o `Blender.rar`), P8-4 (`tools/audit_dependencies.py` e `tools/sbom.py` com tabela de licenças; `docs/SEGURANCA_DEPENDENCIAS.md`; `pip-audit` não instalado, logo não executado), P8-5 (`catalog_anchor/core/blend_probe.py` com worker em subprocesso e timeout; `tests/blender/suite_blend_probe.py` OK no Blender 5.3.1; `docs/SEGURANCA_MODELO_DE_AMEACAS.md`).
- Parcial: P8-4 pinagem das actions por SHA (exige rede).
- Bloqueado: P8-2 (relicenciamento: decisão do titular).

## F9 — Pesquisa e evidência
- Impl.: P9-5, P9-6, P9-7.
- Parcial: P9-1 (`research/verificacao_referencias.md`: 2 de 40 em registro primário; 0 verificáveis offline; o restante exige rede).
- Impl.: P9-2 (`research/cenarios_benchmark_cycles.md` e `.json`, a partir do texto do artigo Cycles/MIC), P9-3 (`research/mapeamento_jogos_educacionais.md` e `.json`, por título e metadados; nenhum texto integral lido).
- Parcial: P9-4 (baseline 5.3.1 reexecutada no Blender real; step de CI em `.github/workflows/blender.yml` compara com a baseline da versão da matriz e emite aviso se ela não existir. Ressalva: a baseline 5.3.1 é de Windows; a comparação no Linux do CI pode reprovar por diferença de plataforma e exige revisão da tolerância. Baselines 4.2/4.5 ainda não existem.)

## Não verificável aqui (exige Blender real / ferramentas externas)
- Execução dentro do Blender: neste ambiente o gate localiza o Blender 5.3.1 (Steam) e executa `blender_extension_cli`, `blender_integration_suite`, `blender_features_suite`, `blender_interchange_suite` e `blender_export_options_suite`. Sem Blender, essas etapas ficam `not_available`. Na execução com Blender 5.3.1 de 2026-12-15, `blender_features_suite` reprovou 1 de 33 casos: ícone `NODE_FRAME` inexistente no 5.3.1 em `catalog_anchor/ui/panel.py` (fora da área desta entrega). Checks de release (`release_freshness`) defasados por `locales/*.json` fora do wheel e do zip.
- Importação automática em Godot, Unity e Unreal (`engine_golden_import` fica `not_available` sem engine configurada).
- `gltfpack`, Khronos Validator, `unrar`, GPG, `mypy`, `codespell`, os runners do GitHub e do Gitea, e Blender 4.2 LTS e 4.5 LTS.
