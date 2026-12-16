# Como o acervo influenciou o Catalog Anchor 1.2.0

| Evidência | Decisão | Artefato/área alterada | Critério de aceitação |
|---|---|---|---|
| Green Software Lab (2021): profiling, hotspots, métricas e benchmarks | Adicionar benchmark de host com warm-up, várias amostras, mediana, p95 e throughput | `tools/benchmark_core.py`, `benchmarks/` e `host-tests/test_benchmark_core.py` | Fixture determinística sem erros; JSON registra ambiente e declara explicitamente o que não mediu |
| Paper Cycles MIC (2015) | Tratar resultados históricos como contexto, não como metas de performance atuais | `research/papers/` e `benchmarks/README.md` | A documentação informa versão/hardware históricos e proíbe comparação entre workloads distintos |
| Dissertação USP sobre padrões de projeto em engines | Manter domínio puro e adaptadores/estratégias substituíveis; tornar a especificação funcional explícita | `docs/ARQUITETURA.md`, `docs/SPEC.md`, `docs/DECISOES_TECNICAS.md` | A especificação descreve contratos observáveis existentes; suíte host continua passando |
| Estudos de experiência de jogador e jogos educacionais | Considerar futuramente uma avaliação estruturada de UX do N-panel, sem inserir regras de jogo ao add-on | `research/` (referência indireta) | Nenhuma funcionalidade é declarada implementada com base apenas nesses títulos |
| Trabalhos sobre geração procedural | Não ampliar o escopo para geração procedural sem requisito comprovado | `research/INTEGRATION_MAP.md` | Nenhum novo gerador procedural foi adicionado |
| Catálogo duplicado e metadados genéricos | Criar catálogo normalizado, exportações bibliográficas conservadoras e trilha de proveniência | `tools/build_research_catalog.py`, `references.*`, `source_occurrences.json` | 74 ocorrências retidas; 40 registros únicos; autor/ano/jornal desconhecidos não são inventados |

## Princípio

Uma fonte só influencia código quando existe uma relação técnica clara com o propósito do produto e um teste que prove o comportamento. Referências indiretas informam decisões ou futuras perguntas; elas não viram requisitos por si mesmas.
