# Instalação, uso e desenvolvimento — Catalog Anchor 1.2.0

## Requisitos

- Blender com `bpy` e operadores FBX/glTF disponíveis; a disponibilidade desses operadores pode depender da versão/instalação.
- Python 3.11+ para testar o núcleo fora do Blender.
- Dependências de desenvolvimento: `pytest`, `jsonschema`, `coverage`, `ruff` e `build` no extra `dev`.

O manifesto mantém o mínimo `blender_version_min = 4.2.0` por compatibilidade histórica; isso não significa que a linha 4.2 esteja em suporte ativo nem que qualquer versão esteja testada. Veja a política em `LIMITATIONS.md`.

## Instalação do add-on

1. Use `release/catalog_anchor-1.2.0-extension.zip`.
2. No Blender, instale o ZIP pelo fluxo **Install from Disk** disponível na sua versão.
3. Ative Catalog Anchor.
4. No Viewport 3D, pressione `N` e abra a aba **Catalog**.

Para gerar o pacote local:

```bash
python tools/pack_extension.py --output release/catalog_anchor-1.2.0-extension.zip
```

Para validar/construir pela CLI oficial Blender:

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
```

O empacotador local garante a estrutura do ZIP, não substitui a validação oficial.

## Fluxo básico

1. Organize cada asset em uma Collection de primeiro nível.
2. Siga `docs/CONVENCOES.md`.
3. Atribua material, UVs e texturas acessíveis.
4. Rode **Validate Scene** ou **Validate Selection + Dependencies**.
5. Corrija os `error`; analise os `warning` antes de exportar.
6. Para uma unidade, selecione o asset e use **Export Selection**.
7. Para várias unidades, use **Batch Export Collections**.
8. Revise `.fbx`/`.glb`/`.gltf`, recursos auxiliares e manifesto `.catalog.json`.

## Opções

- **Include Related Helpers:** adiciona dependências conhecidas por convenção. Não inclui helpers arbitrários.
- **Block if validation fails:** bloqueia a exportação se houver erros no preflight.
- **Overwrite Existing Files:** desativado por padrão; use somente quando quiser substituir arquivos.
- **Export Animations:** opt-in e desativado por padrão; habilita `bake_anim` em FBX ou `export_animations` em glTF. A cena de animação precisa de validação real.
- **Deep Topology Scan:** usa BMesh para contar non-manifold/degenerate; pode demorar em malhas densas.
- **Config Preset / Exporter / limites de orçamento:** escolhem um preset (`character`, `environment`, `fx`, `low_poly`, `ui_3d`, `web_product`, `mobile`), o exportador do registro (`fbx`, `gltf`, `obj`, `usd`, `gltfpack`) e limites que substituem o perfil; `catalog_anchor.toml` ao lado do `.blend` também é lido (precedência: perfil < preset < projeto < diálogo).
- **Material Sidecar JSON / Verify glTF / Khronos Validator / HTML Report:** artefatos e verificações opcionais; o Khronos Validator só roda se estiver instalado.

## Relatórios

- `CatalogAnchor_LastReport`: validação de cena/seleção.
- `CatalogAnchor_LastExport`: execução individual.
- `CatalogAnchor_LastBatchExport`: estado por Collection.
- `<base>.<alvo>.report.html`: relatório HTML autônomo ao lado do manifesto (**Open HTML Report** no painel).

Os arquivos são publicados no destino definido no diálogo, por padrão `//catalog_anchor_exports/` relativo ao `.blend`.

## Exemplo de cena

```bash
blender --background --python examples/blender/create_demo_scene.py -- --output examples/blender/catalog_anchor_demo.blend
```

Essa fixture gera uma mesh ilustrativa, LOD1, colisão UCX e socket parentado. Não é asset comercial.

## Exportação headless

```bash
blender --background cena.blend --python tools/run_headless_export.py -- \
  --target godot --scope selection --output-dir //exports --basename crate
```

Opções: `--target` (perfis de `--list-options`: `unreal`, `unity`, `godot`, `web`, `mobile`, `web_product`), `--scope scene|selection`, `--format FBX|GLB|GLTF` (respeitando o perfil), `--overwrite`, `--allow-invalid`, `--export-animations`, `--preset`, `--config`, `--set CHAVE=VALOR`, `--exporter`, `--export-option`, `--material-sidecar`, `--verify-gltf`, `--khronos`, `--report-html`, `--locale` e `--prep-steps` (somente pré-visualização). Detalhes em `docs/GUIA_DE_USO.md`.

## Testes e quality gate

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python tools/quality_gate.py
```

Com Blender:

```bash
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
python tools/quality_gate.py --with-blender --blender /caminho/para/blender
```

Sem Blender o gate registra a integração como `not_available` (binário ausente) ou `not_run` (não solicitada), nunca como sucesso. Sem `pytest` instalado, use `--test-command` com um runner compatível; o relatório registra o comando usado.

## Khronos glTF Validator

Instale o binário oficial separadamente e execute:

```bash
python tools/validate_gltf.py ./exports --include-referenced-resources --output-dir ./exports/validation --require
```

O Catalog Anchor faz um preflight estrutural local, não uma implementação integral da especificação glTF 2.0.

## ZIP do repositório

```bash
python tools/package_project.py --output ../Catalog-Anchor-1.2.0.zip
```

O empacotador exclui caches, arquivos temporários e saídas de build, inclui fontes, testes, docs, fixtures, plano mestre e os artefatos de `release/`, e gera um arquivo SHA-256 separado. Para regenerar os artefatos de `release/` (ZIP da extensão, wheel, `SHA256SUMS.txt`) e conferir que não estão defasados, veja `release/README.md` e `docs/RELEASE_CHECKLIST.md`.

## Diagnóstico e remoção

Consulte `LIMITATIONS.md` e `QUALITY_REPORT.json`. Falhas do operador aparecem como issues `EXPORT_*`; ausência de exportador deve ser corrigida instalando/habilitando a extensão correspondente do Blender. Desativar o add-on não apaga automaticamente os arquivos exportados.
