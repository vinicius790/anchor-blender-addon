# Contribuindo com o Catalog Anchor

Obrigado por ajudar a melhorar o Catalog Anchor. O projeto separa deliberadamente o domínio Python puro da integração com o Blender; preserve essa fronteira.

## Antes de alterar

1. Leia `README.md`, `docs/ARQUITETURA.md` e `LIMITATIONS.md`.
2. Identifique se a mudança altera o contrato público, o manifesto ou apenas a integração Blender.
3. Não transforme ausência de informação em um valor presumido. Use `None`/`null` quando a origem não tiver medido o dado.
4. Não altere a licença MIT nem remova artefatos legados sem evidência de origem, licença e semântica.

## Ambiente de desenvolvimento

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python tools/quality_gate.py
```

Para mudanças em operadores, coleta de cena ou exportadores, execute também no Blender real:

```bash
blender --background --factory-startup --python tests/blender/run_suite.py
blender --background --factory-startup --python tests/blender/run_suite_features.py
python tools/blender_extension.py all --blender /caminho/para/blender
```

Use sempre `python -B` (ou `PYTHONDONTWRITEBYTECODE=1`) para não criar `__pycache__` na árvore. Depois de alterar `catalog_anchor/`, regenere `release/` conforme `docs/RELEASE_CHECKLIST.md`: o gate reprova artefatos defasados.

Não marque integração como aprovada com base apenas em testes host ou mocks.

## Regras de implementação

- `catalog_anchor/core/` não pode importar `bpy`.
- Funções de domínio devem ser determinísticas e testáveis com DTOs.
- A validação não deve modificar a cena de entrada.
- Erros de exportação precisam produzir falha explícita; nunca criar `.stub`, arquivo vazio ou falso positivo.
- Caminhos externos devem ser confinados ao staging/destino esperado.
- Não sobrescreva arquivos sem consentimento explícito.
- Sempre restaure seleção, objeto ativo e contexto no `finally`.
- Novos códigos de issue devem ser estáveis, específicos e documentados.
- Novas dependências de runtime exigem justificativa, licença compatível e avaliação de empacotamento multiplataforma.

## Alterações no manifesto

Uma mudança incompatível exige, no mesmo pull request:

1. bump de schema version;
2. atualização do JSON Schema;
3. função de migração para versões suportadas;
4. fixture realista por versão;
5. teste de migração e validação;
6. atualização da documentação de manifesto.

Nunca preencha retroativamente valores que a versão antiga não registrou.

## Critério de pronto

- testes host e compilação passam;
- testes Blender reais passam quando a mudança toca integração;
- documentação e changelog refletem comportamento real;
- não há caches, binários temporários ou dados pessoais no commit;
- limitações não verificadas são explicitamente registradas.
