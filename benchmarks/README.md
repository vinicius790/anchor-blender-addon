# Benchmarks do Catalog Anchor

## Benchmark do núcleo Python

Execute a partir da raiz:

```bash
python tools/benchmark_core.py --objects 100,1000,5000 --runs 5 --warmup 1 --target godot --output benchmarks/results/latest.json
```

O benchmark mede separadamente:

- `validate_scene_facts`: validação do snapshot `SceneFacts` no núcleo Python;
- `build_export_manifest`: construção do manifesto a partir do mesmo snapshot.

Para cada estágio registra mínimo, mediana, p95 aproximado por posto mais próximo, máximo e número de execuções. A saída também registra versão do Python, plataforma, CPU informada pelo sistema, contagem de objetos e resumo do relatório.

## Interpretação correta

- A cena é sintética e não abre Blender.
- O benchmark não mede `bpy`, coleta de cena real, BMesh profundo, FBX/glTF, importação de engine, renderização, GPU, consumo de energia nem duração de operação humana.
- Os números dependem de hardware, sistema operacional, versão Python, modo de energia, carga concorrente e tamanho do workload.
- Compare alterações apenas com execução na mesma máquina, mesmo workload, mesma versão/configuração Python e condição operacional semelhante.
- Use profiling para localizar hotspots antes de otimizar. Registre o cenário antes/depois, teste de regressão e impacto funcional.
- O paper Cycles de 2015 usa Blender 2.73 e hardware histórico; seus números não são baseline nem meta para este add-on.

## Próximo nível (ambiente Blender)

A medição de `bpy`/BMesh e exportadores exige uma instalação Blender real e cenas golden representativas. Registre versão exata do Blender, contagem de objetos/vértices/polígonos, uso de `deep_topology`, duração de coleta, validação, FBX/GLB, tamanhos e hashes de saída. Só compare formatos e cenários equivalentes. Não trate benchmark sintético host como substituto do teste de integração.

## Baseline observado nesta preparação (7 dez. 2026)

Ambiente registrado: CPython 3.13.5, Linux x86_64, contagem informada pelo sistema de 3 CPUs lógicas. Foram feitas 1 execução de aquecimento e 3 medições por cenário. Tempos medianos observados:

| Objetos sintéticos | Validação | Construção do manifesto |
|---:|---:|---:|
| 100 | 2,4314 ms | 2,5833 ms |
| 1.000 | 21,6924 ms | 34,8521 ms |
| 5.000 | 110,7535 ms | 272,4980 ms |

Os valores completos, min/p95/max e detalhes do ambiente estão em `benchmarks/results/host-baseline-2026-12-07.json`. São uma observação de uma única máquina/execução; não são SLO, meta de produto ou promessa de desempenho.
