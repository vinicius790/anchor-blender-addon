# Artefatos legados preservados

A auditoria do MVP encontrou dois artefatos sem explicação legível suficiente para atribuir significado seguro. Ambos foram preservados byte a byte no projeto atualizado.

| Caminho | Estado | Decisão |
|---|---|---|
| `docs/SPEC.md` | Tabela extensa de índices e hashes de 64 bits sem descrição de origem, algoritmo, payload ou semântica | Preservado; não reinterpretar nem remover sem fonte/autoria |
| `fixtures/vectors.bin` | Arquivo binário de fixtures sem formato ou consumidor identificado | Preservado; sem parser e sem alegação de finalidade |

## SHA-256 desta cópia recebida

- `docs/SPEC.md`: `59e06ae4d59655822843a6a4523f85dfa2de5d3bab4abd8f2216955bea2bf583`
- `fixtures/vectors.bin`: `7ebcb355835eb64128e2b701a9ead9ab104e030f8b529f11c78779164d27e87e`

Os hashes são somente identificadores de integridade da cópia recebida no ambiente. Não identificam autoria, licença nem conteúdo semântico. Antes de reutilizar o binário em produção, documente origem, versão do formato e licença.
