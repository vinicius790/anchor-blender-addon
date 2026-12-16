# Auditoria do Blender.rar — proveniência e qualidade do acervo

## Escopo da inspeção

O arquivo recebido contém 37 entradas (36 arquivos e um diretório). Foram verificados os nomes, tamanhos, hashes, os dois ZIPs internos, metadados dos índices, a extração textual e as primeiras páginas dos PDFs únicos. A auditoria não trata os nomes de arquivos como prova do conteúdo. A verificação de identidade dos PDFs é reproduzível por `tools/audit_research_archive.py` (seção "Auditoria automatizada de identidade dos PDFs" abaixo) e o resultado versionado está em `audit/pdf_identity_audit.json`.

## Achados principais

| Elemento de origem | Quantidade declarada | Conteúdo efetivamente verificado | Tratamento no projeto |
|---|---:|---|---|
| Catálogo JSON/CSV | 74 registros | 40 combinações únicas de título e URL; 34 ocorrências são repetições | Preservados em bruto e normalizados sem perder as 74 ocorrências |
| Acervo `Super_Acervo_1000...zip` | 1.000 fichas | 1.001 Markdown (1 índice + 1.000 fichas); 10 categorias metodológicas × 100 fichas; **371 textos distintos** após normalizar a numeração e somente 40 URLs distintas (os mesmos 40 pares título/URL); texto gerado por modelo (`TEXT_TEMPLATE_COLLECTION`) | Não importado como 1.000 estudos independentes; ZIP original preservado dentro do RAR de origem |
| PDFs de teses/jogos (nomes distintos) | 11 | Todos os 11 têm SHA-256 idêntico (SHA-1 `A3A4209BF6…`, 243.145 bytes, 19 páginas) e conteúdo real do relatório *Green Software Lab: Towards an Engineering Discipline for Green Software* (arXiv:2108.03028, cs.SE, 2021); sem relação com Blender. Nove títulos alegados distintos para o mesmo arquivo (`PDF_SAME_CONTENT_DIFFERENT_CLAIMS`) | Nenhum foi duplicado na biblioteca. Rotulados errado (`PDF_MISLABELED`); conteúdo identificado sob o título real e ligado ao arXiv. Os 11 registros do catálogo com títulos homônimos continuam **sem texto integral local** (`REFERENCE_LOCAL_COPY_IS_DIFFERENT_WORK`) |
| PDFs “Tomo I” e “Tomo II” | 2 | SHA-256 idêntico (SHA-1 `A70C77BCDA…`, 3,9 MB, 8 páginas); conteúdo real é *Modeling Advection on Directed Graphs using Matérn Gaussian Processes for Traffic Flow* (arXiv:2201.00001, math.NA), sobre advecção-difusão em grafos e processos gaussianos; sem relação com Blender | Rotulados errado; não usado como fundamento técnico do add-on; ambos preservados no RAR original |
| PDF de Cycles | 1 | *Acceleration of Blender Cycles Path-Tracing Engine Using Intel Many Integrated Core Architecture* (2015), 13 páginas (SHA-1 `F68E9F4831…`); a capa declara CC BY 4.0; **única evidência sobre Blender** do conjunto (`evidence_role = blender_evidence`) | Cópia única incluída em `papers/`; usada apenas como contexto histórico de benchmark |
| ZIP `Pacote_Completo...zip` | 3 arquivos | JSON de referências, dossiê muito curto e PDF de 3 páginas (`Artigo_Referencia_Blender.pdf`, SHA-1 `790A592136…`) cujo conteúdo é *Mídia, opinião pública e política* (Paulo Kramer, 1999), não relacionado ao Blender (`PDF_CLAIMS_BLENDER_UNRELATED`) | Não promovido a documentação Blender; arquivo interno permanece no RAR preservado |
| BibTeX / RIS / XML originais | 74 registros em cada catálogo | Autores, periódico, ano 2025 e tipo de publicação foram preenchidos genericamente e não são confiáveis como metadados por registro | Gerados novos BibTeX/RIS com apenas título/URL e aviso de verificação pendente |
| 10 arquivos `Estudo_*.md` | 10 | Textos metodológicos genéricos, com caracteres substituídos por `?`, sem revisão individual de dez pesquisas reais | Não apresentados como sínteses científicas verificadas |
| Índice de repositórios | 1 | Links para páginas de busca gerais (GitHub, Zenodo, Figshare, OSF, DOAB, DOAJ, BDTD, SciELO e CORE), não repositórios/datasets específicos comprovados | Registrado como ponto de partida de pesquisa, não como seleção validada |

## Hashes que evidenciam as duplicatas

- 11 PDFs: `71254754ddc3c3c0bd58e9f0c09b02abe440e0b3e5221a0931eb85a52cd42490` (243.145 bytes cada).
- 2 PDFs “Tomo”: `9c0ec88674d888e77aa774fe22e12904b7f3ec77bd0aa55cc3676d3d02a4502e` (4.018.868 bytes cada).
- PDF Cycles: `cf051a2995275fab2e644b1413dff4f9b12b4cc958dae7dec881f397e26a5fdb` (778.232 bytes).
- PDF `Artigo_Referencia_Blender.pdf` (dentro do ZIP `Pacote_Completo...`): `37d2e0d0f9bc432818a54b80fb30d1bb89dd0d6c41da4def3c96a29813393140` (11.543 bytes).
- Prefixos SHA-1 (os mesmos usados nos ids `dup-…` do relatório): `A3A4209BF6` (11 PDFs), `A70C77BCDA` (2 PDFs "Tomo"), `790A592136` (Mídia), `F68E9F4831` (Cycles).

## Auditoria automatizada de identidade dos PDFs (P9-7)

`tools/audit_research_archive.py` lê o `Blender.rar` (RAR 5; membros comprimidos são lidos com `UnRAR p` direto para a memória, nada é extraído para disco) ou um `.zip`, e para cada membro, inclusive ZIPs aninhados, calcula SHA-1/SHA-256, confere tamanho e CRC32, agrupa duplicatas e extrai do PDF o título (Info, XMP, primeiro marcador), a contagem de páginas, o carimbo arXiv e DOIs. A identidade verificada vem de um registro curado por SHA-256 embutido na ferramenta (ou de `--identities`), conferido contra o carimbo arXiv/DOI extraído; o nome do arquivo é tratado apenas como **alegação**. O relatório é determinístico (chaves ordenadas, sem data, caminhos relativos à raiz) e é regenerado com:

```bash
python tools/audit_research_archive.py                # grava research/audit/pdf_identity_audit.json
python tools/audit_research_archive.py --check        # código 6 se o relatório versionado divergir
python tools/audit_research_archive.py --stdout --json --fail-on error
```

Resultado versionado (15 PDFs em 4 conteúdos distintos):

| Conteúdo (SHA-1) | Cópias | Identidade verificada | Papel como evidência | Estado dos nomes |
|---|---:|---|---|---|
| `A3A4209BF6…` | 11 | *Green Software Lab…* — arXiv:2108.03028 [cs.SE] | `not_blender_evidence` | 11 rotulados errado; 9 títulos alegados distintos |
| `A70C77BCDA…` | 2 | *Modeling Advection on Directed Graphs…* — arXiv:2201.00001 [math.NA] | `not_blender_evidence` | 2 rotulados errado |
| `790A592136…` | 1 | *Mídia, opinião pública e política* (1999) | `not_blender_evidence` | 1 rotulado errado (nome alega Blender) |
| `F68E9F4831…` | 1 | *Acceleration of Blender Cycles Path-Tracing Engine…* — DOI 10.1007/978-3-319-24369-6_7 | `blender_evidence` | coerente |

Totais: 14 PDFs rotulados errado (5 deles alegam Blender no nome sem tratar de Blender), 11 cópias redundantes, 1 coleção gerada por modelo (`Super_Acervo_1000`: 1.001 Markdown, 371 textos distintos, 40 URLs), 21 issues de severidade `error` e 14 `warning`. Das 40 referências únicas do catálogo, 2 (5,0 %) têm metadados verificados em registro primário; 38 permanecem `unverified` (P9-1).

Códigos de issue estáveis: `PDF_MISLABELED`, `PDF_CLAIMS_BLENDER_UNRELATED`, `PDF_SAME_CONTENT_DIFFERENT_CLAIMS`, `PDF_DUPLICATE_CONTENT`, `PDF_IDENTITY_UNVERIFIED`, `PDF_IDENTITY_CONFLICT`, `PDF_FILENAME_TITLE_MISMATCH`, `PDF_INVALID_HEADER`, `PDF_ENCRYPTED`, `PDF_TITLE_UNAVAILABLE`, `PDF_PARSE_INCOMPLETE`, `TEXT_TEMPLATE_COLLECTION`, `REFERENCE_LOCAL_COPY_IS_DIFFERENT_WORK`, `RESEARCH_LOCAL_FILE_*` e os de estrutura do arquivo (`ENTRY_*`, `NESTED_*`, `ARCHIVE_*`); a lista completa com severidades está em `ISSUE_CATALOG` na ferramenta. Códigos de saída: 0 ok, 1 issues no nível de `--fail-on`, 2 uso inválido, 3 entrada inválida/limite, 4 UnRAR ausente ou falhou, 5 integridade (CRC), 6 `--check` divergente, 7 falha ao gravar.

Garantias e limites:

- Somente leitura: o RAR nunca é modificado, nenhum membro é gravado em disco, o UnRAR roda sem shell, com tempo limite e saída limitada; há limites de tamanho por membro, orçamento total, número de membros e profundidade de ZIPs aninhados.
- O leitor de PDF é mínimo (objetos indiretos, *object streams*, `FlateDecode` sem preditor). PDFs criptografados não têm metadados lidos e nomes de arquivo truncados em ~80 caracteres são comparados por prefixo.
- A identidade "verificada" é uma decisão curada e rastreável (campo `verification` de cada registro); a ferramenta detecta quando o carimbo arXiv/DOI do PDF contradiz o registro (`PDF_IDENTITY_CONFLICT`), mas não consulta a rede.
- O teste `host-tests/test_research_audit_cli.py` falha se alguma fonte de `evidence_sources.json` apontar para PDF local que não seja sobre Blender, ou se `research/` passar a conter outro PDF.

## O que pode ser aproveitado

1. **Cycles / desempenho:** o estudo de 2015 descreve paralelização OpenMP e avaliação de kernels de renderização. É útil para lembrar de controlar carga, hardware e repetição de medições; não fornece metas de performance para a validação/exportação atual e usa Blender 2.73 e hardware antigo.
2. **Green Software Lab:** o relatório real encontrado dentro dos 11 PDFs duplicados discute hotspots, profiling, métricas, code smells e refatorações relacionadas a eficiência. Foi usado para adicionar benchmark repetível e disciplina de medição de regressões. O Catalog Anchor não mede energia elétrica.
3. **Padrões de projeto em motores de jogos:** o registro USP de Thiago Matias Busso (2006) é relacionado indiretamente à arquitetura modular. Reforça a separação já existente entre domínio puro, adaptadores, serviços e exportadores; nenhum trecho de código foi copiado.
4. **Geração procedural:** a dissertação USP sobre geração procedural é adjacente à criação de conteúdo, mas não justifica introduzir geração de assets no escopo. Permanece como referência de acompanhamento, não como implementação.
5. **Avaliação da experiência de jogador e jogos educacionais:** alguns títulos podem inspirar futura avaliação de usabilidade da interface, mas não demonstram requisitos de exportação 3D. Não foram convertidos em funcionalidades.

## Limites da auditoria

- Um título e uma URL não provam que o documento foi lido, nem que o documento usa Blender.
- Somente as fontes explicitamente marcadas em `evidence_sources.json` têm conteúdo ou metadados verificados no nível ali descrito.
- A classificação das referências não verificadas é triagem de título/URL, não revisão por pares nem avaliação de qualidade.
- As 1.000 fichas não foram incorporadas uma a uma porque isso inflaria o projeto com duplicação e conteúdo-modelo, sem acrescentar evidência.
- O RAR original é mantido para rastreabilidade e reavaliação futura.

## Arquivos adicionais de suporte

- O `.tex` original contém texto-modelo com interrogações no lugar de caracteres acentuados, uma síntese genérica e referências repetidas; não é uma revisão sistemática com método reproduzível.
- O grafo JSON declara `DataCatalog` e 74 `scholarlyWorks`, mas replica os mesmos registros do índice e herda a associação genérica a Blender. As dez dimensões metodológicas são taxonomia sugerida, não conteúdo de dez revisões realizadas.
- O XML contém 74 records com tipos bibliográficos genéricos; o campo `Text/PeerReviewedArticle` não foi verificado para cada item e não é preservado como fato no catálogo normalizado.
- O acervo original de BibTeX preenche autores, periódico e ano de forma genérica (inclusive 2025), enquanto os RIS não individualizam autores e repetem tipo/ano/periódico. Esses campos foram descartados na normalização conservadora.
- A planilha CSV tem 74 linhas de dados e repete o escore de origem; ela não acrescenta informação bibliográfica independente ao JSON.
