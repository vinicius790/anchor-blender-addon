# Checklist manual: import golden no Unreal Engine

Procedimento manual para o import golden no Unreal Engine. Não há editor do Unreal headless neste repositório; o gate
reporta `engine_golden_import` como `not_available` (ou `not_run` quando `UNREAL_EDITOR_CMD` está definido), e o resultado
desta lista é o único registro aceito da verificação.

## Entradas

1. Gere a cena dourada (ver `godot.md`, passo 1): `golden_scene.fbx` em `CATALOG_ANCHOR_GOLDEN_OUT`.
2. Valores esperados: `fixtures/golden/interchange_expected.json`.

## Passos

- [ ] Crie um projeto Unreal (registre a versão exata do Engine usada: ____) e importe `golden_scene.fbx` com o Content Browser.
- [ ] Nas opções de importação, registre **Import Uniform Scale**, **Normal Import Method** e **Import Materials**; mantenha o padrão e anote.
- [ ] Confira o número de triângulos de `GOLD_Block` (12) e `GOLD_Scaled` (12) no Static Mesh Editor (Stats).
- [ ] Confira as dimensões do Bounds em centímetros (o Unreal usa cm): `GOLD_Block` 100 x 200 x 300, `GOLD_Scaled` 50 x 50 x 50.
- [ ] Confira o centro no mundo (cm, Z-up, mão esquerda): `GOLD_Block` (100, -200, 50) e `GOLD_Scaled` (-200, 0, 50). Anote se o eixo Y foi espelhado.
- [ ] Confira os slots de material: 2 em `GOLD_Block`, 1 em `GOLD_Scaled`.
- [ ] Anote o resultado: `PASS`, `FAIL` ou `N/A`, com o motivo de qualquer `FAIL`.

## Resultado

| Data | Versão do Unreal | Formato | Resultado | Observação |
|---|---|---|---|---|
| | | fbx | não executado | |
