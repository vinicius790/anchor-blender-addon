# Checklist manual: import golden no Godot

Procedimento manual para o import golden no Godot. A automação headless ainda não existe; por isso o gate
reporta `engine_golden_import` como `not_available` (ou `not_run` quando `GODOT_BIN` está definido), e o
resultado desta lista é o único registro aceito da verificação.

## Entradas

1. Gere a cena dourada em todos os formatos:

   ```powershell
   $env:CATALOG_ANCHOR_GOLDEN_OUT = "$env:TEMP\golden_out"
   blender --background --factory-startup --python tests/blender/run_suite_interchange.py
   ```

   Saem `golden_scene.fbx`, `golden_scene.glb`, `golden_scene.obj` e `golden_scene.usda` em `golden_out`.
2. Valores esperados: `fixtures/golden/interchange_expected.json`.

## Passos

- [ ] Copie `golden_scene.glb` para um projeto Godot 4.x novo (registre a versão exata do Godot usada: ____).
- [ ] Importe e abra a cena. Confira o número de triângulos de `GOLD_Block` (12) e `GOLD_Scaled` (12) no Inspector da malha.
- [ ] Confira as dimensões em metros: `GOLD_Block` 1 x 2 x 3, `GOLD_Scaled` 0.5 x 0.5 x 0.5 (tolerância 0.0001).
- [ ] Confira o centro no mundo: `GOLD_Block` (1, -2, 0.5) e `GOLD_Scaled` (-2, 0, 0.5). Atenção ao eixo Y-up do Godot.
- [ ] Confira os materiais: `GOLD_Block` com 2 superfícies (vermelho e azul), `GOLD_Scaled` com verde.
- [ ] Repita com `golden_scene.fbx` (o FBX importado pelo Godot 4 usa o importador de cena; anote eventuais diferenças).
- [ ] Anote o resultado por formato: `PASS`, `FAIL` ou `N/A`, com o motivo de qualquer `FAIL`.

## Resultado

| Data | Versão do Godot | Formato | Resultado | Observação |
|---|---|---|---|---|
| | | glb | não executado | |
| | | fbx | não executado | |
