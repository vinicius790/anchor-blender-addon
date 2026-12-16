# Cenários de benchmark derivados do artigo Cycles/MIC (P9-2)

Fonte: `research/papers/acceleration-of-blender-cycles-path-tracing-2015.pdf` (Jaroš et al., 2015, CC BY 4.0 indicada na capa). O conteúdo foi lido a partir do texto dos fluxos do PDF: a seção 3 (benchmark) e a Tabela 4 (tempos em minutos). A versão estruturada está em `research/cenarios_benchmark_cycles.json`.

## O que o artigo mede

- **Benchmark 1 (Tatra T87):** 1,2 milhão de triângulos, iluminação HDRI, com texturas, resolução 2048 × 2048. Varia tamanho de tile, resolução e contagem de amostras.
- **Benchmark 2 (Bones):** 7,7 milhões de triângulos gerados de imagens CT, sem texturas. Usado para o OpenCL.
- **Configurações:** CPU16, OMP16, OMP8CPU2, GPU, MIC, OMP15MIC e OMP8CPU2MIC, com tiles de 32 a 1024 px.
- **Hardware:** nó do Anselm com dois Intel Xeon E5-2470, Intel Xeon Phi 5110P e NVIDIA Tesla K20m.

## Cenários adotados para o Catalog Anchor

| ID | Base no artigo | Adaptação ao add-on | Estado |
|---|---|---|---|
| C1 | Tamanho de tile (Tabelas 1 e 4) | Varredura do tamanho do lote de objetos em preflight | Documentado |
| C2 | Com e sem textura (Benchmarks 1 e 2) | Mesma malha com e sem materiais de imagem | Documentado |
| C3 | 1,2 M contra 7,7 M triângulos | Cenas sintéticas em 10^5, 10^6 e 10^7 triângulos | Parcial: `bench_bpy.py` cobre `foreach_get` e BMesh em tamanho fixo |
| C4 | CPU, GPU, MIC e híbridos | Excluído: o add-on não distribui trabalho entre dispositivos | Fora do escopo |
| C5 | Uma execução por célula | Mediana e mínimo com 5 repetições e 1 aquecimento | Implementado em `tests/blender/bench_bpy.py` |

## Limites

- Os tempos do artigo são de 2015, de hardware específico e de um Blender anterior. Não servem como meta.
- O artigo mede o kernel de renderização do Cycles. O add-on não renderiza, então nenhum número do artigo é reaproveitado.
- As tabelas não trazem variância. Por isso as medições novas usam mediana de repetições.
