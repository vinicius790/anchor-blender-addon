# Artefatos de distribuição — Catalog Anchor 1.2.0

Esta pasta pode conter dois artefatos com finalidades diferentes:

- `catalog_anchor-1.2.0-extension.zip`: extensão Blender instalável, com `blender_manifest.toml` e `__init__.py` na raiz do ZIP e licença MIT incluída. Foi gerada pelo empacotador local. A validação/build da CLI oficial do Blender ainda precisa ser executada em um computador com Blender instalado.
- `catalog_anchor_blender-1.2.0-py3-none-any.whl`: distribuição Python do pacote. Não substitui a extensão Blender nem instala o add-on no Blender; é destinada a ambientes Python compatíveis.

Ambos os artefatos contêm o mesmo conteúdo de `catalog_anchor/` (código, `presets/*.json`, `schemas/*.json`, `LICENSE` e `blender_manifest.toml`), sem `__pycache__`, e são reprodutíveis (membros ordenados, data fixa; `SOURCE_DATE_EPOCH` respeitada). O gate (`release_freshness`) reprova artefatos defasados em relação ao código.

Para regenerar (depois da última alteração no código):

```bash
python tools/pack_extension.py --output release/catalog_anchor-1.2.0-extension.zip
python tools/build_wheel.py --output-dir release
python tools/check_release.py release --write-checksums release/SHA256SUMS.txt
python tools/quality_gate.py
```

Para validar e construir pelo mecanismo oficial da versão Blender instalada:

```bash
python tools/blender_extension.py all --blender /caminho/para/blender
```

Não use este README como prova de execução no Blender: consulte `QUALITY_REPORT.json` para o estado das verificações realizadas nesta preparação (`blender_extension_cli`, `blender_integration_suite` e `blender_features_suite` ficam `not_available` sem o binário do Blender).

Os hashes SHA-256 da extensão e do wheel estão em `release/SHA256SUMS.txt` (gerados por `check_release --write-checksums`, que só grava se a auditoria não tiver erros). Não há assinatura OpenPGP. O arquivo do repositório principal tem seu próprio checksum ao lado do ZIP completo.
