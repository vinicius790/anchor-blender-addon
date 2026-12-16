# Biblioteca de pesquisa do Catalog Anchor

Esta biblioteca reúne **somente o que pode ser preservado com proveniência clara** do `Blender.rar` fornecido. Ela não considera automaticamente que um arquivo cujo nome menciona Blender tenha relação com Blender, nem transforma títulos repetidos em publicações distintas.

## Conteúdo

- `source_archive/Blender.rar`: cópia binária integral do arquivo recebido. `source_archive/SHA256SUMS.txt` registra o hash dos artefatos principais preservados.
- `source_data/references_raw.json` e `references_raw.csv`: cópias dos índices originais de referências, sem correção silenciosa.
- `source_occurrences.json`: as 74 ocorrências bibliográficas tal como fornecidas, incluindo linhas repetidas e pontuações declaradas.
- `references.json`, `references.csv`, `references.bib` e `references.ris`: catálogo normalizado de 40 pares únicos título/URL, com proveniência e metadados desconhecidos mantidos como desconhecidos.
- `evidence_sources.json`, `evidence_sources.bib` e `evidence_sources.ris`: quatro fontes com correspondência/metadados mais bem estabelecidos e aplicação recomendada ao projeto.
- `SOURCE_AUDIT.md` e `audit/archive_audit.json`: auditoria de duplicatas, conteúdo incompatível com nomes, metadados e acervo de fichas.
- `audit/pdf_identity_audit.json`: auditoria **determinística** de identidade dos PDFs por hash (SHA-1/SHA-256), metadados do próprio PDF e registro curado; gerada por `tools/audit_research_archive.py` (ver abaixo).
- `papers/acceleration-of-blender-cycles-path-tracing-2015.pdf`: único PDF do RAR cujo conteúdo examinado trata diretamente do Blender; licença CC BY 4.0 indicada na própria capa.

## Material que não deve ser citado como evidência

A auditoria por hash (`audit/pdf_identity_audit.json`) mostrou que **nome de arquivo não é evidência**:

- 11 PDFs com títulos distintos (jogos educacionais, Bioquímica, termodinâmica etc.) são o **mesmo arquivo** (SHA-1 `A3A4209BF6…`), o relatório *Green Software Lab* (arXiv:2108.03028, engenharia de software); não tratam de Blender nem dos temas dos nomes.
- Os dois PDFs `Tomo_I`/`Tomo_II` são idênticos (SHA-1 `A70C77BCDA…`) e tratam de advecção-difusão em grafos (arXiv:2201.00001), não de Blender.
- O PDF `Artigo_Referencia_Blender.pdf` do ZIP interno é uma resenha de ciência política de 1999.
- Somente `papers/acceleration-of-blender-cycles-path-tracing-2015.pdf` (Cycles/Intel MIC, 2015) é evidência sobre Blender.
- `Super_Acervo_1000...zip` é material **gerado por modelo**: 1.001 Markdown (1 índice + 1.000 fichas), 371 textos distintos, 40 URLs. Não cite como "1.000 estudos"; ele foi preservado só no RAR de origem.
- Os 11 registros do catálogo cujos títulos coincidem com os PDFs rotulados errado continuam **sem texto integral local**; a ausência do PDF correto é registrada, não preenchida com outro arquivo.

Regra: um PDF só entra em `papers/` e em `evidence_sources.json` (`local_file`) depois de ter a identidade (título, autores/identificador, assunto) lida no próprio conteúdo e registrada. `host-tests/test_research_audit_cli.py` impede que `research/` passe a apontar para PDF de outro assunto.

## Auditar o acervo (somente leitura)

```bash
python tools/audit_research_archive.py            # regrava audit/pdf_identity_audit.json
python tools/audit_research_archive.py --check    # falha (código 6) se o relatório versionado estiver desatualizado
python tools/audit_research_archive.py --stdout --json --fail-on error   # uso em CI/triagem
python tools/audit_research_archive.py --help     # opções e códigos de saída
```

Requisitos: Python 3 (somente biblioteca padrão) e, para os membros comprimidos do RAR, `UnRAR`/`unrar` no `PATH`, em `WinRAR\UnRAR.exe` (Program Files), em `--unrar` ou na variável `CATALOG_ANCHOR_UNRAR`. Nada é extraído para disco e o `.rar` nunca é modificado. Para registrar uma nova identidade verificada, passe `--identities arquivo.json` (`schema` `catalog-anchor.pdf-identities/v1`, com `sha256`, `title`, `subject`, `blender_related`, `verification` e, se houver, `identifiers`/`year`) ou inclua-a no registro embutido e documente a verificação em `SOURCE_AUDIT.md`.

## Regerar os formatos bibliográficos

```bash
python tools/build_research_catalog.py
```

O gerador usa `research/source_data/references_raw.json` como fonte. Ele não inventa autores, anos, periódicos ou DOI. Os campos ausentes permanecem ausentes nos arquivos BibTeX e RIS.

## Como interpretar os estados

- `verified_primary_record`: os metadados básicos foram comparados a um registro primário institucional.
- `inspected_pdf` / `inspected_pdf_content`: conteúdo real do PDF foi aberto e examinado.
- `unverified`: o título e a URL foram transcritos do catálogo de origem, mas os metadados externos e o texto completo não foram validados.
- `relevance_to_catalog_anchor`: avaliação de relação com o escopo do produto, não uma avaliação de qualidade científica.

A pontuação `score` do acervo original é preservada apenas como `source_claimed_scores`. Não foi fornecida fórmula, escala nem método, portanto ela não é usada como nota de confiança, citação, impacto ou relevância.

## Política de atualização

Ao adicionar uma publicação, registre a URL/DOI, o registro primário consultado, a data de verificação, a licença e quais partes do texto foram de fato lidas. Não converta metadados de busca em resultados experimentais. Registre separadamente evidência científica, decisão de engenharia e implementação no código.

Fontes com metadados/conteúdo verificados também estão disponíveis em `evidence_sources.bib` e `evidence_sources.ris`, separados do catálogo não verificado original.
