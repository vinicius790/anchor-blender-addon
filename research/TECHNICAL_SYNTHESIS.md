# Síntese técnica das fontes aproveitáveis

Esta síntese separa o que o documento realmente estuda do que pode ser transferido metodologicamente ao Catalog Anchor. Ela não substitui a leitura integral das referências externas nem transforma correlação temática em requisito.

## 1. Desempenho do Blender Cycles em arquitetura MIC (2015)

**Fonte:** Milan Jaroš et al., *Acceleration of Blender Cycles Path-Tracing Engine Using Intel Many Integrated Core Architecture*, CISIM 2015, pp. 86–97, DOI `10.1007/978-3-319-24369-6_7`. O PDF fornecido foi inspecionado e sua capa declara CC BY 4.0.

O estudo investiga kernels computacionalmente intensivos do Cycles e propõe paralelização OpenMP; compara CPU multi-core/multi-socket, Intel Xeon Phi 5110P e NVIDIA Tesla K20m. O texto identifica a base como Blender 2.73. Portanto, resultados de hardware/algoritmo são históricos e não representam o Blender moderno nem o Catalog Anchor.

**Transferência legítima:** registrar workload, hardware, versão, warm-up, repetição, duração e gargalo; comparar estratégias apenas quando o trabalho é equivalente. Isso orientou o benchmark host, que mede validação e construção de manifesto. Não foram copiados algoritmos de renderização, dependências OpenMP ou valores de speedup.

## 2. Green Software Lab — relatório final (2021)

**Fonte:** Rui Abreu et al., *Green Software Lab: Towards an Engineering Discipline for Green Software*, arXiv:2108.03028, relatório final de projeto (2021). O PDF real apareceu onze vezes sob nomes diferentes no RAR; os onze arquivos possuem o mesmo SHA-256.

O relatório trata de engenharia de software orientada a desempenho/consumo energético, identificação de hotspots, profiling, métricas de código, code smells, refatorações e avaliações empíricas. Sua finalidade não é validar assets Blender; a ligação com este produto é indireta, por práticas de engenharia.

**Transferência legítima:** otimizações devem partir de profiling e medições repetíveis; não usar tamanho do repositório ou número de funcionalidades como proxy de qualidade; registrar o que não foi medido. Por isso o benchmark do Catalog Anchor separa etapas e declara que não mede eletricidade. Não se afirma que o Catalog Anchor seja energeticamente eficiente sem um instrumento de medição de energia e protocolo apropriado.

## 3. Padrões de projeto em motores de jogos (USP, 2006)

**Fonte:** Thiago Matias Busso, *Soluções reutilizáveis no domínio de jogos computacionais: a aplicação de padrões de projeto no desenvolvimento de motores de jogos*, dissertação USP, 2006, DOI `10.11606/D.3.2006.tde-07122006-142908`.

O registro institucional confirma o trabalho e seu foco em padrões de projeto para motores de jogos. A conexão com o Catalog Anchor é indireta: um add-on que integra APIs externas também se beneficia de limites claros, dependências isoladas e pontos de extensão substituíveis.

**Transferência legítima:** preservar o núcleo puro, manter `bpy` nos adaptadores, manter a coordenação nos serviços e escolher exportadores por contrato injetável. A arquitetura já existente foi documentada de forma mais explícita; não foi copiado código da dissertação.

## 4. Geração procedural de conteúdo para jogos em tempo real (USP, 2022)

**Fonte:** Leonardo Tortoro Pereira, *Arquitetura e desenvolvimento de um sistema de geração procedural de múltiplos conteúdos para jogos eletrônicos em tempo real*, Universidade de São Paulo, registro institucional 2023.

É uma linha adjacente à produção de conteúdo 3D, mas não ao contrato principal de preflight e exportação. O próprio título não demonstra que o Catalog Anchor precise gerar meshes, ambientes ou conteúdo procedural.

**Decisão:** manter como referência de fronteira e não implementar um gerador procedural nesta versão. Uma ampliação de escopo dependeria de requisitos, modelo de dados, UX e testes próprios.

## 5. Estudos sobre experiência de jogador e jogos educacionais

O catálogo lista títulos sobre UX de jogos, jogos didáticos, aprendizagem, serious games e inclusão. A maior parte desses registros não teve metadados nem conteúdo integral verificados nesta etapa, e não foi demonstrada conexão direta com o add-on.

**Uso possível, não implementado:** uma avaliação futura do painel Blender pode usar tarefas observáveis, tempo para concluir fluxo, taxa de erro e feedback de usuários. Esses estudos não autorizam afirmar que o N-panel já foi avaliado nem justificam alterar o propósito do produto.

## 6. Fontes excluídas como fundamento técnico

- Os arquivos `Tomo_I` e `Tomo_II` são idênticos e o conteúdo real é pesquisa de modelagem de fluxo de tráfego em grafos com processos gaussianos; não é um tratado Blender.
- O PDF no ZIP interno é *Mídia, opinião pública e política* (Paulo Kramer, 1999); trata de comunicação/política, não de Blender ou pipeline 3D.
- Os onze PDFs nomeados como teses diversas não são onze estudos: são cópias binariamente idênticas de um único relatório Green Software Lab.
- As 1.000 fichas são documentos-modelo gerados a partir de 40 pares de referência e não 1.000 resumos científicos independentes.

Esses itens continuam no RAR original para preservar o material recebido, mas não foram usados para justificar código ou requisitos.
