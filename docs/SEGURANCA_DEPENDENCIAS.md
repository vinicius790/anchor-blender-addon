# Segurança de dependências: auditoria, SBOM e licenças (P8-4)

O add-on não tem dependência de runtime: o `bpy` vem do próprio Blender e o núcleo `catalog_anchor/core/` usa só a biblioteca padrão. As dependências listadas em `pyproject.toml` são de desenvolvimento (testes, lint e build).

## Ferramentas

| Ferramenta | O que faz | Comando |
|---|---|---|
| `tools/audit_dependencies.py` | Lê as dependências declaradas, mostra a licença instalada de cada uma e a classe (permissiva, copyleft, não declarada). Roda `pip-audit` **somente se ele já estiver instalado**; não instala nada. | `python tools/audit_dependencies.py --output relatorio.md` (`--json`, `--strict`, `--run-pip-audit`) |
| `tools/sbom.py` | Gera SBOM CycloneDX 1.5 dos artefatos de `release/` (hash SHA-256, licença e purl de cada componente) e a tabela de licenças em Markdown. Valida o próprio arquivo. | `python tools/sbom.py release --output sbom.cdx.json --license-table tabela.md` ; `python tools/sbom.py --validate sbom.cdx.json` |
| `.github/dependabot.yml` | Abre PRs de atualização para os ecossistemas `github-actions` e `pip`. | (automático no GitHub) |

## Estado desta rodada (sem rede e sem instalar nada)

- **`pip-audit`: não executado.** Não está instalado neste ambiente, e nada foi instalado para esta verificação. Quando estiver disponível, `--run-pip-audit` o chama e o resultado entra no relatório.
- **Dependências de desenvolvimento: licença não verificada.** `build`, `coverage`, `jsonschema`, `pytest` e `ruff` não estão instaladas aqui. O relatório marca cada uma como "não instalado: licença não verificada" e não supõe a licença.
- **Dependências de runtime: nenhuma.** O único componente do add-on é o próprio pacote.
- **Pinagem das actions por SHA: pendente.** As actions em `.github/workflows/` usam tag de versão (`actions/checkout@v7`, `actions/setup-python@v7`, `actions/upload-artifact@v4`). Resolver o SHA exige consultar o GitHub, o que não é possível sem rede.

## Tabela de licenças do SBOM (artefatos de `release/`)

| Componente | Versão | Tipo | Licença | SHA-256 (início) |
|---|---|---|---|---|
| catalog_anchor | 1.2.0 | application | MIT | `8466c2158f770023…` |
| catalog-anchor-blender | 1.2.0 | library | MIT | `c33db56428d17a6b…` |

Dependências de desenvolvimento (não instaladas nesta rodada):

| Dependência | Grupo | Especificador | Licença |
|---|---|---|---|
| build | dev | >=1.2 | não verificada |
| coverage | dev | >=7.6 | não verificada |
| jsonschema | dev | >=4.23 | não verificada |
| pytest | dev | >=8.3 | não verificada |
| ruff | dev | >=0.11 | não verificada |

## Regra para novas dependências

1. Declarar em `pyproject.toml` com faixa mínima e registrar a licença na tabela acima.
2. Dependência copyleft forte (GPL, AGPL) não entra no pacote MIT. Dependência de desenvolvimento nunca é distribuída, mas a licença continua sendo registrada.
3. Rodar `python tools/audit_dependencies.py --strict` antes do release. Em `--strict`, dependência não instalada vira bloqueante.

Licenças das referências analisadas (repositórios de estudo, não dependências): `docs/LICENCAS_TERCEIROS.md`.
