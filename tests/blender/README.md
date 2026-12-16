# Integração Blender headless

Todas as suítes desta pasta exigem o Blender real. O `pytest` no Python do sistema não as substitui, e os testes em
`host-tests/` usam `bpy` falso. Cada suíte termina com um marcador; o gate exige o marcador, não só o código de saída.

| Suíte | Cobertura | Marcador de sucesso |
|---|---|---|
| `run_suite.py` | Registro, coleta, FBX/GLB reais, isolamento de batch por Collection | `CATALOG_ANCHOR_BLENDER_INTEGRATION_OK` |
| `run_suite_features.py` | Fatos reais, regras, cópias temporárias, sidecar, preparação assistida, snapshot, exportadores, manifesto 3.1, operadores e painel | `CATALOG_ANCHOR_BLENDER_FEATURES_OK` |
| `run_suite_interchange.py` | Import golden, round-trip e cena animada (FBX, glTF/GLB, OBJ, USD) | `CATALOG_ANCHOR_BLENDER_INTERCHANGE_OK` |
| `run_suite_export_options.py` | Opções declaradas no registro contra o RNA dos operadores do Blender | `CATALOG_ANCHOR_BLENDER_EXPORT_OPTIONS_OK` |
| `run_suite_lod_material.py` | Geração de LOD opt-in por cópias, material expandido de node groups, pivô e undo | `CATALOG_ANCHOR_BLENDER_LOD_MATERIAL_OK` |

## Como executar

Localize o Blender com `BLENDER_EXE` (ou informe `--blender`). Depois:

```powershell
$env:BLENDER_EXE = "C:\caminho\para\blender.exe"
python tools/quality_gate.py --with-blender --skip-tests   # CLI oficial + as quatro suítes, com marcadores
```

Ou, uma suíte por vez:

```bash
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
blender --background --factory-startup --python tests/blender/run_suite_interchange.py
blender --background --factory-startup --python tests/blender/run_suite_export_options.py
```

### Localização do Blender

`tools/blender_extension.py` e `tools/quality_gate.py` usam a mesma ordem de precedência:

1. `--blender <caminho>` (se o caminho não existir, falha; não há busca em outro lugar);
2. `BLENDER_EXE` (`BLENDER_BIN` é aceito por compatibilidade);
3. `blender` no `PATH`;
4. instalações padrão: biblioteca Steam (inclusive as listadas em `libraryfolders.vdf`) e `Blender Foundation` no Windows; `Blender.app` no macOS.

No gate, `blender_location` registra o executável e a origem. Sem Blender, as etapas viram `not_available`; com
`--with-blender`, viram `failed`. `--skip-blender` as marca como `not_run`.

### Execução isolada (sem tocar no perfil do usuário)

Para não ler ou gravar preferências e não criar `__pycache__`, aponte o Blender para um diretório descartável:

```powershell
$env:BLENDER_USER_RESOURCES = "C:\caminho\curto\bl_user"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:TEMP = "C:\caminho\curto\bl_tmp"; $env:TMP = $env:TEMP
& "C:\...\blender.exe" --background --factory-startup --python tests/blender/run_suite_interchange.py
```

Mantenha `TEMP` curto: o Windows limita caminhos a 260 caracteres e os arquivos temporários de staging das exportações são longos.

## Suíte de integração (`run_suite.py`)

Registra e desregistra o add-on, constrói meshes, material e socket temporários, coleta a cena, valida relações e
realiza exportações FBX e GLB reais. A suíte também verifica que a exportação em lote limita o conteúdo de cada arquivo
à Collection selecionada, evitando exportar a cena inteira por engano.

## Suíte de funcionalidades (`run_suite_features.py`)

Exercita com Blender real o que os testes host só cobrem com dublês: coleta de fatos (custom properties, tags, modifiers,
shape keys, duplicatas vinculadas, UV, convexidade `UCX_`, topologia profunda, node groups), regras sobre fatos reais,
exportação por cópias temporárias, sidecar de materiais, preparação assistida (dry-run e undo), snapshot pré-export,
exportadores FBX/glTF/OBJ/USD, manifesto 3.1 validado contra o JSON Schema e operadores/painel.
Cada funcionalidade roda numa cena vazia nova e imprime `PASS <nome>` ou `FAIL <nome>`. Um `DeprecationWarning` ou
`FutureWarning` emitido por `catalog_anchor/` durante uma funcionalidade a reprova.

## Suíte de intercâmbio (`run_suite_interchange.py`)

Cobre P1-6 (import golden), P1-7 (round-trip) e P1-8 (cena animada), por formato:

* **Import golden e round-trip.** A cena dourada (`GOLD_Block`, caixa 1 x 2 x 3 m com dois materiais; `GOLD_Scaled`, cubo com escala 0.5 e um material)
  é exportada pelo registro do add-on, reimportada pelo operador oficial do Blender e comparada com
  `fixtures/golden/interchange_expected.json`: triângulos (exato), slots e cores lineares, dimensões e centro no mundo
  (eixos e escala) e UVs. Tolerâncias: comprimentos 0.0001 m; cor linear 0.001.
  A malha importada é identificada pelo nome do objeto ou pelo nome dos dados, porque o USD nomeia a malha pelos dados.
* **Cena animada.** Rig com dois ossos e rotação, objeto com ação empurrada para NLA, e shape key animada. Depois de exportar
  e reimportar, a suíte confere os tipos de animação que sobreviveram, contra `fixtures/golden/animation_capabilities.json`.
  Qualquer mudança nessa lista exige evidência de execução real na versão do Blender.

Para gerar os arquivos da cena dourada e usá-los nos checklists de engine:

```powershell
$env:CATALOG_ANCHOR_GOLDEN_OUT = "$env:TEMP\golden_out"
blender --background --factory-startup --python tests/blender/run_suite_interchange.py
```

## Suíte de opções de exportação (`run_suite_export_options.py`)

Lê a lista exata de propriedades de `bpy.ops.export_scene.fbx`, `export_scene.gltf`, `wm.obj_export` e `wm.usd_export` e
confere cada opção declarada em `catalog_anchor/exporters/registry.py`: existência, tipo, escolhas do enum, padrão e
faixa dentro dos limites rígidos do RNA. Divergências conhecidas ficam em `fixtures/golden/export_options_known_gaps.json`;
qualquer divergência nova reprova, e uma lacuna corrigida sem remover a entrada também reprova.

Com `CATALOG_ANCHOR_OPTIONS_DUMP=<arquivo.json>`, grava o dump completo por versão do Blender (usado como artefato de CI).
A matriz derivada está em `docs/EXPORT_OPTIONS_MATRIX.md`.

## Checklists de engine (`checklists/`)

Godot, Unity e Unreal não rodam headless neste repositório. Cada checklist descreve o import manual da cena dourada e o que
conferir (triângulos, dimensões, centro, materiais). O resultado registrado no checklist é a única prova aceita enquanto
o gate reporta `engine_golden_import` como `not_available`.

## Gate e CI

* `python tools/quality_gate.py --with-blender` executa a CLI oficial (`extension validate` e `build`) e as quatro suítes,
  exigindo cada marcador. `blender_version_matrix` confere que `.github/workflows/blender.yml` contém `blender_version_min`
  e as linhas 4.2 LTS, 4.5 LTS e 5.x.
* `.github/workflows/blender.yml` executa o gate em 4.2.0, 4.5.0 e 5.3.1 no Linux e envia logs, versões do Blender,
  o dump de opções e os SHA-256 dos ZIPs como artefatos.
* `.gitea/workflows/ci.yml` é o espelho para Gitea Actions (runner `bpy-latest`, `BLENDER_EXE` configurado no runner).

Os resultados desta pasta em um ambiente específico ficam no `QUALITY_REPORT.json` do gate, nunca em cópias deste README.
