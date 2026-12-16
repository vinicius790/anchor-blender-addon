# Roadmap — Catalog Anchor

Este arquivo aponta para o plano e resume o que falta. A fonte de verdade do plano é
[`docs/PLANO_MESTRE_CATALOG_ANCHOR.md`](docs/PLANO_MESTRE_CATALOG_ANCHOR.md); o estado item a item (Impl., Parcial, Pendente,
Bloqueado, Ext.) fica em [`docs/PLANO_STATUS.md`](docs/PLANO_STATUS.md). Este roadmap não repete esse estado para não envelhecer.

## Marcos

| Marco | Conteúdo | Situação |
|---|---|---|
| F0 — Baseline | Gate de qualidade, licenças, manifesto, CI host, `CODEOWNERS` e este roadmap | Em andamento: falta o login real no `CODEOWNERS` e o remote (P0-3) |
| F1 — Runtime real | Blender real em CI e na máquina do mantenedor, matriz de versões, import golden e round-trip | Em andamento: suítes de intercâmbio, matriz e opções RNA implementadas; execução no CI pendente |
| F2 — Qualidade de asset | Regras de UV, colisão, nomenclatura e preparação assistida | Implementado em grande parte; geração de LOD fora de escopo |
| F3 — Formatos e perfis | FBX, glTF, OBJ, USD, gltfpack e perfis de engine | Implementado; importação real nas engines é manual |
| F4 — UX, batch e operação | Painel, lote, relatório e snapshot | Parcial |
| F5 — Distribuição | Extensão, wheel, SBOM e índice de repositório | Parcial; submissão ao repositório oficial bloqueada |
| F6–F9 | Integrações, showcase, segurança e pesquisa | Parcial ou pendente |

## Próximos passos de F1 (validação em Blender)

1. Executar `.github/workflows/blender.yml` no GitHub nas versões 4.2.0 LTS, 4.5.0 LTS e 5.3.1 e anexar os logs.
2. Confirmar a matriz 4.2/4.5 no Blender real e registrar o dump de opções (`CATALOG_ANCHOR_OPTIONS_DUMP`) de cada versão em
   [`docs/EXPORT_OPTIONS_MATRIX.md`](docs/EXPORT_OPTIONS_MATRIX.md).
3. Corrigir as duas lacunas de `global_scale` listadas em `fixtures/golden/export_options_known_gaps.json`.
4. Executar os checklists de engine em [`tests/blender/checklists/`](tests/blender/checklists/) (Godot, Unity, Unreal) e
   registrar os resultados.

## Pendências sem data

* Geração de LOD (P2-4, P3-5): hoje o add-on só valida razão e monotonicidade; nenhuma decisão de escopo está registrada.
* Áudio e VSE fora do núcleo (P6-6): decisão registrada em `docs/PLANO_STATUS.md`.
* Relicenciamento (P8-2): decisão do titular, bloqueada.
