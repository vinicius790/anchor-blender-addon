# Showcase do Catalog Anchor (F7)

Material de vídeo e de demonstração gerado por código, sem ferramentas externas: o `tools/showcase.py` usa o
FFmpeg que já vem embutido no Blender 5.3.1 (H.264 + AAC no contêiner MPEG4) e a biblioteca padrão do Python.
Nada desta pasta depende de rede, de download ou de um editor de vídeo instalado.

Os comandos sem Blender rodam direto no Python; os que renderizam precisam do Blender real e são executados
com `--background --factory-startup --python tools/showcase.py -- <comando>`.

## Preset de saída (P7-4)

| Campo | Valor |
|---|---|
| Resolução | 720 × 1280 (9:16) |
| Taxa | 30 fps (24, 25 e 60 também são aceitos pelo validador) |
| Vídeo / áudio | H.264 / AAC, trilha silenciosa de 44,1 kHz |
| Duração de cada asset | 8 s (240 quadros) |

`python tools/showcase.py preset` imprime o preset; `python tools/showcase.py probe <arquivo.mp4>` lê as caixas do
MP4 e informa cada divergência em relação ao preset, sem decodificar o vídeo.

## Comandos

| Comando | Blender? | Entrega |
|---|---|---|
| `preset` | não | Preset validado (P7-4) |
| `probe` | não | Dimensões, fps, quadros e codecs de MP4 (P7-4) |
| `step-label` | não | Rótulo `Passo N – título` do template (P7-1) |
| `captions` | não | Roteiro JSON validado e gravado em SRT e JSON (P7-6) |
| `transcribe` | não (exige STT local) | Transcrição de um áudio com um motor local `whisper` (P7-10) |
| `reveal` | sim | Revelação `clay` ou `wireframe` → render por WIPE, com as legendas opcionais (P7-2, P7-3) |
| `pair` | sim | Par de 8 s por asset: `<asset>_white_model.mp4` e `<asset>_final.mp4` (P7-11) |
| `turntable` | sim | Quadros da órbita e close-ups em PNG (P4-11, P7-7) |
| `still` | sim | Quadro de verificação com o rótulo do passo (P7-1) |
| `template` | sim | `.blend` de template de tutorial, com o preset aplicado (P7-1) |
| `end-card` | sim | Cartão final padronizado em PNG (P7-5) |
| `stress` | sim | As quatro cenas de estresse autorais, em `.blend` e `stress_catalog.json` (P7-8) |

Exemplo (sem gravar nada no projeto, use uma pasta temporária):

```
blender --background --factory-startup --python tools/showcase.py -- pair --output <pasta> --basename crate --seconds 8
```

## Revelações (P7-2, P7-3)

- `reveal --mode clay`: a sequência começa com um modelo cinza (material de sobreposição) e um WIPE revela o
  render final. Os dois lados são renderizados com o motor pedido (Workbench por padrão).
- `reveal --mode wireframe`: a sequência começa com as arestas dos triângulos (nó Wireframe no EEVEE, que é o
  motor usado nesse modo). O Workbench não desenha o wireframe no render, por isso o modo troca o motor.

## Legendas (P7-6)

O roteiro usa o formato `catalog-anchor-captions` (ver `catalog_anchor/core/captions.py`). `captions` valida e
grava `.srt` e `.captions.json`. Na API Python, `encode_sequence_mp4(..., captions=track)` transforma cada legenda
em uma faixa de texto da VSE no canal 5, no quadro correspondente a `start_ms`/`end_ms` a 30 fps; legendas fora
do clipe são descartadas. Os comandos `reveal` e `pair` ainda não têm flag para legendas.

## Cenas de estresse (P7-8)

Geradas por código com sementes fixas (`tools/showcase.py`, `STRESS_SCENES`). Os contadores de objetos e triângulos
estão em `docs/showcase/stress_catalog.json` e são conferidos no Blender pela suíte
`tests/blender/run_suite_showcase.py`.

- `scifi`: nave de sci-fi, casco com anéis, aletas e antena.
- `station`: estação orbital, anel central com raios e módulos.
- `ruin`: ruína, paredes quebradas e blocos caídos (sementes fixas).
- `arches`: arcos paramétricos, uma sequência de arcos de seção quadrada.

As cenas não são gravadas como binários no repositório: `stress` as regenera do código. Não há malha, textura
ou código de terceiros nelas; o material é do próprio projeto, sob a mesma licença do restante.

## Template de tutorial (P7-1)

O roteiro de passos está em `docs/showcase/roteiro_tutorial.md`. O `template` gera o `.blend` de referência (um
asset, chão, câmera e luz com o preset), e o `still` sobrepõe o rótulo `Passo N – título` sobre o viewport.

## Par de previews e turntable por asset (P4-11, P7-7, P7-11)

Para cada asset, `pair` grava dois vídeos de 8 s (o modelo branco e o final) e `turntable` grava os quadros da
órbita e os quatro close-ups. O código que planeja a órbita e os close-ups está em
`catalog_anchor/application/turntable.py` e é testado sem Blender. O resultado pode ser anexado ao manifesto
(`artifacts.turntable`).

## Transcrição (P7-10): o que não foi executado

O `transcribe` é um adaptador. Ele procura um motor local (`whisper` no PATH), chama-o com a saída em JSON,
converte os segmentos para legendas validadas e grava SRT e JSON. Não há modelo de fala neste ambiente nem rede
para baixá-lo, então:

- nenhum áudio foi transcrito;
- os vídeos de referência não foram transcritos;
- sem motor local, o comando diz que a transcrição não foi executada e não tenta baixar nada.

Extrair a trilha de áudio dos vídeos também exige uma ferramenta externa; o adaptador recebe um arquivo de áudio
pronto.

## Fixtures de animação (P4-10)

`fixtures/animation/build_casters_fixture.py` gera `casters_cart.blend` (um carrinho de 96 quadros com quatro
casters) e `casters_cart.expected.json`. A suíte `tests/blender/run_suite_animation_fixture.py` confere se a
regeneração é idêntica e se a exportação glTF/GLB leva os canais de animação.

## Verificação

- Testes host sem Blender: `host-tests/test_showcase_tool.py`, `test_showcase_fixtures_contract.py`,
  `test_turntable_plan.py`, `test_preview_ortho_raster.py`, `test_pre_export_snapshot_store.py`,
  `test_report_pdf_bom.py`.
- Testes no Blender 5.3.1: `tests/blender/run_suite_showcase.py` e `tests/blender/run_suite_animation_fixture.py`.
