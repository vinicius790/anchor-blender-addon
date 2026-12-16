# Integrações, distribuição e automação (F5 e F6 do plano)

Este documento descreve o que o Catalog Anchor faz fora do núcleo validável: integrações opt-in, Asset Browser,
validação de assets importados, menu radial, instalação offline e geração assistida de CHANGELOG. Estado de cada
item está em `docs/PLANO_STATUS.md`; o plano completo é `PLANO_DESENVOLVIMENTO_CATALOG_ANCHOR.md` (pasta acima do repositório).

## Princípios comuns

- **Sem rede por padrão.** Kitsu e webhook fazem dry-run; só enviam com `--publish`/`--send`. A validação de assets importados
  é local, e o módulo `imported_assets.py` tem teste AST que impede imports de rede ou de processos.
- **Segredos só por variáveis de ambiente** (`CATALOG_ANCHOR_KITSU_TOKEN`, `CATALOG_ANCHOR_WEBHOOK_SECRET`...). Nunca entram no
  manifesto, no `.blend`, em relatórios ou em logs.
- **`catalog_anchor/core/` nunca importa `bpy`** nem este pacote de integrações. Código que depende do Blender recebe
  `bpy` por parâmetro (`asset_browser_bpy`) ou fica em `adapters/`, `application/` e `operators/`.
- **Nada muda a cena durante validação.** Marcar um asset é metadado (`asset_data`); não altera transformações, malhas ou materiais.

## Mapa de itens

| Item | Entrega | Verificação |
|---|---|---|
| P5-4 wheel offline e CLI headless | `tools/build_wheel.py`, `pip --no-index` (seção abaixo) | Exercitado no Python 3.15 com venv temporária (removida); wheel sem `locales/*.json` (ver seção) |
| P5-5 SemVer e CHANGELOG assistido | `tools/changelog_assist.py` | `host-tests/test_integrations_p5_p6.py` |
| P6-2 Asset Browser, catálogos e miniaturas | `integrations/asset_browser.py` (puro, com CLI headless), `integrations/asset_browser_bpy.py` | Blender 5.3.1: `tests/blender/run_suite_integrations.py`; host: `test_p62_asset_browser_cli.py` |
| P6-5 assets importados de IA/geração (só validar) | `integrations/imported_assets.py`, ferramenta MCP `validate_imported_assets` | Blender 5.3.1 (exportações reais) e `host-tests/test_imported_assets_policy.py` |
| P6-6 áudio e VSE | Decisão abaixo | `host-tests/test_integrations_p5_p6.py` |
| P6-7 menu radial e atalho | `integrations/radial_menu.py` | Blender 5.3.1 (registro, atalho, remoção). **Ligação pendente**, ver abaixo |

## P6-2: Asset Browser e catálogos

Fluxo: exporte com validação local até `export.status == "verified"`; depois planeje e aplique as marcas.

```python
from catalog_anchor.integrations import asset_browser, asset_browser_bpy
plan = asset_browser.plan_asset_marks(manifest)        # recusa status diferente de "verified" (EXPORT_NOT_VERIFIED)
result = asset_browser_bpy.mark_assets(bpy, plan, library_dir="Biblioteca", generate_previews=True)
asset_browser_bpy.write_asset_library(bpy, result.marked, "Biblioteca/pacote.blend")   # opcional: .blend só com os assets
```

- Catálogos: `Catalog Anchor/<destino>/<perfil>` (e os ancestrais). O UUID é UUID5 do caminho, com namespace fixo; o mesmo
  manifesto gera o mesmo arquivo. Colisões (`UCX_`, `UBX_`, sockets) não viram assets; ficam em `plan.skipped`.
- `blender_assets.cats.txt` é mesclado com o existente. Catálogos do usuário são preservados. O mesmo caminho com outro UUID
  gera `CATALOG_CONFLICT` e nada é sobrescrito.
- Gravação atômica (`.tmp` + `os.replace`); erros de permissão viram `LIBRARY_WRITE_FAILED` com a orientação de conferir permissões.
- `write_asset_library` recusa gravar sobre o `.blend` aberto (`LIBRARY_IS_OPEN_FILE`) e exige ao menos um asset (`NOTHING_MARKED`).
- Miniaturas: `asset_generate_preview`; o resultado é `generated`, `empty` (todos os pixels zerados) ou `error: ...`
  por objeto, sem abortar a marcação.

CLI headless (sem Blender) para gerar o catálogo na biblioteca antes de marcar os objetos no Blender:

```text
python -m catalog_anchor.integrations.asset_browser cadeira.catalog.json                        # mostra o plano
python -m catalog_anchor.integrations.asset_browser cadeira.catalog.json --library Biblioteca   # grava blender_assets.cats.txt
python -m catalog_anchor.integrations.asset_browser cadeira.catalog.json --json                 # plano em JSON
```

Códigos de saída: `0` ok, `1` erro acionável (código estável entre colchetes em stderr, como `[EXPORT_NOT_VERIFIED]`,
`[NOTHING_MARKED]` ou `[MANIFEST_INVALID]`), `2` uso inválido. A CLI não marca assets; isso continua em
`asset_browser_bpy.mark_assets`. Manifestos e catálogos com BOM UTF-8 são aceitos (o PowerShell 5.1 grava BOM por padrão).
Conferido com o wheel instalado offline: o catálogo gerado tem `Catalog Anchor`, `web` e `web_product` com UUIDs estáveis.

Verificado no Blender 5.3.1: marcação, `catalog_id`, descrição e tags; reexecução sem duplicar; `.blend` de biblioteca
recarregado com `bpy.data.libraries.load(assets_only=True)` preservando asset, UUID, tags, malha e fake user; conflito detectado.

Limites: `catalog_simple_name` é somente leitura no Blender 5.3 (o nome exibido vem do arquivo de catálogos pelo `catalog_id`);
a árvore visual do Asset Browser não foi observada (não há janela em modo `--background`). Para ver a biblioteca, aponte uma
biblioteca de assets da preferência para a pasta.

## P6-5: assets importados de IA e geração (somente validação)

`imported_assets.validate_imported_assets(paths, root=pasta)` lê os arquivos da pasta-raiz e reporta: formato suportado e
permitido, tamanho máximo, assinatura do arquivo (GLB, glTF, OBJ, FBX, USDA/USDC/USDZ), estrutura do glTF/GLB (versão, chunks,
JSON), referências externas (existência ao lado do asset) e entradas seguras de ZIP (USDZ). O SHA-256 vai no relatório.

Política (constante `PRIVACY_POLICY`, copiada em cada relatório): rede `none`, zero envios, o asset não é importado nem
alterado, e o relatório não guarda conteúdo nem caminho absoluto. Recusados sem leitura: caminho fora da raiz (inclusive por
link simbólico) e arquivo acima do limite.

```text
python -m catalog_anchor.integrations.imported_assets --root Assets/IA cena.glb textura_modelo.obj
python -m catalog_anchor.integrations.imported_assets --root Assets/IA --json cena.glb
```

Códigos de saída: `0` tudo aprovado, `1` algo reprovado, `2` uso inválido. Ferramenta MCP `validate_imported_assets`
(somente leitura, dentro da pasta de trabalho do servidor).

Códigos de erro estáveis: `REMOTE_URI`, `ABSOLUTE_PATH`, `PATH_OUTSIDE_ROOT`, `EXTERNAL_FILE_MISSING`, `GLB_LENGTH_MISMATCH`,
`GLB_EXTERNAL_URI`, `GLTF_VERSION_UNSUPPORTED`, `FBX_SIGNATURE`, `USD_SIGNATURE`, `ZIP_UNSAFE_ENTRY`, `FILE_TOO_LARGE`, entre outros.

Verificado no Blender 5.3.1 com GLB, glTF separado (com `.bin` externo), OBJ, USDC e USDZ exportados pelo próprio Blender
(todos aprovados), e com um glTF hostil (URI remota, caminho absoluto, fuga da raiz, arquivo ausente), todos reprovados
com o código correto.

## P6-6: áudio e VSE

**Decisão:** áudio (mixagem, STT, voz, sincronização) e o editor de sequências (VSE) **ficam fora do core e do pacote de
integrações**. Eles existem só no pipeline de vídeo do showcase (P7), que roda fora da extensão. O núcleo, a aplicação,
os exportadores, os adaptadores e as integrações não usam `aud`, `sequence_editor` nem `bpy.types.Sound`.

Exceção documentada: `catalog_anchor/operators/feedback.py` usa `aud` apenas para um aviso sonoro opcional de conclusão
de exportação. Ele vive na camada de UI, pode ser desligado e suas falhas são silenciadas. Não é parte do núcleo.
O teste `test_audio_and_vse_stay_out_of_core_layers_and_the_only_sound_use_is_documented` garante que essa seja a única exceção.

## P6-7: menu radial e atalho

`integrations/radial_menu.py` define o menu pie `CATALOG_MT_radial_pie` com as ações validar cena, exportar seleção,
exportar coleções, preparar assets e abrir relatório, e o atalho **Shift+Alt+C** no 3D Viewport (em `wm.keyconfigs.addon`,
sem alterar o keymap do usuário). `register()` e `unregister()` são idempotentes.

**Ligação pendente (fora desta área):** `catalog_anchor/__init__.py` ainda não chama o módulo. Para ativar, o registro do pacote
precisa chamar `radial_menu.register()` ao final do `register()` e `radial_menu.unregister()` no início do `unregister()`.
Sem essa ligação, o menu existe e foi verificado, mas não aparece no Blender.

Verificado no Blender 5.3.1: operadores de todas as ações existem, ícones válidos, atalho criado uma vez mesmo com dois
`register()`, remoção limpa, registro reexecutável e nenhum conflito com o atalho padrão do 3D Viewport. Não foi testado
o disparo do pie em janela real (sem interface em `--background`).

## P5-4: wheel offline e CLI headless

Gerar o wheel sem rede e sem `setuptools`:

```text
python tools/build_wheel.py -o dist
```

Instalar sem índice (somente arquivos locais; o wheel não declara dependências de execução):

```text
python -m venv <pasta-temporaria>/venv
<pasta-temporaria>/venv/Scripts/python -m pip install --no-index --find-links dist catalog-anchor-blender
```

Exercitado com `pip --no-index --find-links`, Python 3.15 e venv em pasta temporária (removida ao fim). Depois da instalação,
`import catalog_anchor` e `python -m catalog_anchor.integrations.imported_assets --help`, `...kitsu --help`, `...webhook --help`
e `...asset_browser --help` imprimiram a ajuda com código 0, a partir de uma pasta fora do repositório (para não importar o
código-fonte). O wheel contém os módulos de `integrations/` (`asset_browser`, `asset_browser_bpy`, `imported_assets`, `kitsu`,
`radial_menu`, `webhook`) e nenhum `__pycache__`.

**Limite conhecido:** `[tool.setuptools.package-data]` do `pyproject.toml` não declara `locales/*.json`. Por isso o wheel não
contém os catálogos de idioma adicionais e `catalog_anchor.i18n` não os encontra quando instalado pelo wheel (o diretório
`locales/` não existe na instalação). A correção é acrescentar `"locales/*.json"` à lista de `catalog_anchor` em
`pyproject.toml`; ela está fora da área desta entrega. O teste `test_docs_consistency.py::test_package_data_covers_every_non_python_file`
aponta o mesmo problema.

CLI headless que exige Blender: `blender --background cena.blend --python tools/run_headless_export.py -- --target godot --output-dir out`.
Ela não está no wheel (depende do executável do Blender).

## P5-5: SemVer e CHANGELOG assistido

```text
python tools/changelog_assist.py --commits msgs.txt               # dry-run: imprime o rascunho e a próxima versão
python tools/changelog_assist.py --commits msgs.txt --write      # grava: "## Unreleased" fica vazio no topo
python tools/changelog_assist.py --version 1.3.0 --date 2026-12-20
```

- Versão atual lida de `catalog_anchor/blender_manifest.toml`, validada com a mesma implementação SemVer do `check_release`.
- Bump: `BREAKING CHANGE:` ou `tipo!:` gera MAJOR; `feat` gera MINOR; `fix`, `perf`, `refactor`, `style`, `revert` geram PATCH;
  `docs`, `test`, `build`, `ci`, `chore` só entram nas notas. Sem nenhum commit que libere versão, o comando recusa
  (`NOTHING_TO_RELEASE`) até que `--version` seja informado.
- `--version` precisa ser maior que a atual (`VERSION_NOT_GREATER`) e não pode já existir no CHANGELOG (`VERSION_ALREADY_RELEASED`).
- O arquivo de commits é informado pelo mantenedor (uma mensagem por linha, por exemplo `git log --format=%s`). A ferramenta
  não executa git. Ela não altera as versões nos arquivos de código; isso continua no `quality_gate` (`check_version_consistency`).

## Testes

- Host (sem Blender): `host-tests/test_asset_browser_catalog.py`, `test_p62_asset_browser_cli.py`, `test_imported_assets_policy.py`,
  `test_integrations_p5_p6.py`.
- Blender 5.3.1: `blender --background --factory-startup --python tests/blender/run_suite_integrations.py`
  (imprime `CATALOG_ANCHOR_BLENDER_INTEGRATIONS_OK`).
- Pulado neste ambiente: o teste de link simbólico que aponta para fora da raiz (o sistema não permite criar links).
