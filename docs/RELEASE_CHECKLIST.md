# Checklist de release

## Pré-release

- [ ] Atualizar uma única versão em `pyproject.toml`, `catalog_anchor/blender_manifest.toml`, `catalog_anchor/__init__.py`, ferramentas e changelog.
- [ ] Confirmar que o JSON Schema e as migrações acompanham qualquer alteração de manifesto.
- [ ] Revisar `README.md`, `LIMITATIONS.md`, `docs/IMPLEMENTATION_STATUS.md` e exemplos.
- [ ] Executar `python -m pytest -q` e `python tools/quality_gate.py` (sem `pytest`, use `--test-command`); conferir a contagem real de testes em `QUALITY_REPORT.json`.
- [ ] Executar `ruff check .` caso Ruff esteja instalado/configurado.
- [ ] Regenerar os artefatos de `release/` **depois** da última alteração em `catalog_anchor/` (`SOURCE_DATE_EPOCH` fixa as datas dos membros):
  - `python tools/pack_extension.py --output release/catalog_anchor-X.Y.Z-extension.zip`
  - `python tools/build_wheel.py --output-dir release`
  - `python tools/check_release.py release --write-checksums release/SHA256SUMS.txt`
- [ ] Confirmar `release_freshness`, `release_audit`, `sbom_cyclonedx` e `extension_repository_index` como `passed` no gate (artefato defasado reprova).
- [ ] Confirmar que não restou `__pycache__`/`*.pyc` na árvore (`python -B` sempre) nem nos pacotes.

## Validação Blender

- [ ] Executar `python tools/blender_extension.py all --blender <blender>`.
- [ ] Executar `blender --background --factory-startup --python tests/blender/run_suite.py`.
- [ ] Executar `blender --background --factory-startup --python tests/blender/run_suite_features.py`.
- [ ] Instalar o pacote ZIP em uma instalação Blender limpa.
- [ ] Confirmar registro/desregistro, painel, validação de cena e relatórios.
- [ ] Exportar um FBX e um GLB reais; inspecionar tamanhos, transforms, materiais, texturas, armatures, animações e hierarquia.
- [ ] Validar GLB/GLTF com Khronos Validator e recursos externos habilitados.

## Validação de destino

- [ ] Importar FBX no projeto Unreal Engine-alvo e validar colisões, LODs, sockets e escala.
- [ ] Importar FBX e/ou GLB no projeto Unity-alvo com os importadores instalados.
- [ ] Importar GLB/GLTF no projeto Godot-alvo.
- [ ] Testar o runtime Web escolhido e todas as extensões declaradas.
- [ ] Verificar material/shading, texturas, orientação, pivôs e animações nos projetos reais.

## Empacotamento e publicação

- [ ] `python tools/pack_extension.py --output release/catalog_anchor-X.Y.Z-extension.zip`.
- [ ] Conferir `blender_manifest.toml` e `__init__.py` na raiz do ZIP de extensão, e `presets/*.json`, `schemas/*.json` e `LICENSE` dentro do pacote.
- [ ] Executar teste de integridade do ZIP e conferir `release/SHA256SUMS.txt`.
- [ ] Gerar SBOM (`python tools/sbom.py release --output sbom.cdx.json`) e o repositório de extensões (`python tools/build_extension_repo.py --help`) quando for publicar.
- [ ] Gerar pacote completo de fontes e incluir relatório de qualidade da execução.
- [ ] Revisar licença e canal de distribuição com todos os titulares.
- [ ] Publicar somente depois de todos os gates aplicáveis passarem; registrar explicitamente qualquer exceção.
