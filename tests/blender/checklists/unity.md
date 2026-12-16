# Checklist manual: import golden na Unity

Procedimento manual para o import golden na Unity. Não há editor da Unity headless neste repositório; o gate
reporta `engine_golden_import` como `not_available` (ou `not_run` quando `UNITY_EDITOR` está definido), e o resultado
desta lista é o único registro aceito da verificação.

## Entradas

1. Gere a cena dourada (ver `godot.md`, passo 1): `golden_scene.fbx` e `golden_scene.obj` em `CATALOG_ANCHOR_GOLDEN_OUT`.
2. Valores esperados: `fixtures/golden/interchange_expected.json`.

## Passos

- [ ] Crie um projeto Unity (registre a versão exata do Editor usada: ____) e copie `golden_scene.fbx` para `Assets/`.
- [ ] Selecione o FBX no Project e confira em **Model > Scale Factor** e **Convert Units** o que a Unity aplicou; registre o valor.
- [ ] Arraste o FBX para a cena. Confira os triângulos de `GOLD_Block` (12) e `GOLD_Scaled` (12) pelo Mesh Filter/Statistics.
- [ ] Confira as dimensões do Bounds em metros, considerando a escala registrada no passo anterior: `GOLD_Block` 1 x 2 x 3, `GOLD_Scaled` 0.5 x 0.5 x 0.5.
- [ ] Confira o centro no mundo em Unity (Y-up, mão esquerda): o eixo X pode ser espelhado em relação ao Blender; anote a convenção observada.
- [ ] Confira os materiais: 2 slots em `GOLD_Block` e 1 em `GOLD_Scaled`, com cores próximas de vermelho/azul e verde.
- [ ] Repita com `golden_scene.obj` (o importador OBJ da Unity não cria materiais PBR completos; anote o que chegou).
- [ ] Anote o resultado por formato: `PASS`, `FAIL` ou `N/A`, com o motivo de qualquer `FAIL`.

## Resultado

| Data | Versão da Unity | Formato | Resultado | Observação |
|---|---|---|---|---|
| | | fbx | não executado | |
| | | obj | não executado | |
