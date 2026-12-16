# Modelo de ameaças do manifesto e de arquivos de entrada (P8-5)

Escopo: o que chega de fora ao Catalog Anchor e pode fazer mal ao usuário ou ao host. São três entradas: o manifesto JSON e os caminhos que ele contém, os arquivos glTF/OBJ/USD de assets importados, e os arquivos `.blend` recebidos de terceiros. Para segredos e rede, ver `SECURITY.md`; para release e assinatura, `docs/SEGURANCA_RELEASE.md`.

## Ameaças e controles

| # | Ameaça | Controle | Onde é testado |
|---|---|---|---|
| T1 | Caminho do manifesto ou de saída escapando da raiz (`../`, absoluto, drive diferente) | `core/paths.py` confina o destino; o caminho é normalizado antes da escrita | `host-tests/test_paths.py`, `host-tests/test_export_service.py::test_export_service_rejects_traversal`, `host-tests/test_materials_engines.py::test_write_confines_output_to_root_dir`, `host-tests/test_report_html_render.py::test_write_report_html_confines_to_root`, `host-tests/test_security_hardening_2.py` (bytes nulos) |
| T2 | Symlink apontando para fora da raiz | Resolução do caminho real antes da leitura; arquivo fora da raiz não é lido e seu caminho não é mostrado | `host-tests/test_imported_assets_policy.py::test_file_outside_root_is_not_read_and_its_path_is_not_reported`; `test_symlink_pointing_outside_the_root_is_blocked` é ignorado neste Windows por falta de permissão de link simbólico |
| T3 | ZIP-slip em pacotes de extensão ou de wheel (membros com `..` ou absolutos) | Auditoria da estrutura ZIP (ZIP-slip, symlinks, assinatura do arquivo) em `tools/check_release.py` | `host-tests/test_release_tools_check.py::test_zip_slip_variants` |
| T4 | URI externa, traversal ou buffer fora do arquivo de origem em glTF | Apenas `data:` e arquivos vizinhos existentes são aceitos; URI remota, absoluta ou com `..` vira erro de exportação | `host-tests/test_gltf_validation.py` (`test_gltf_rejects_external_path_traversal`, `test_gltf_rejects_buffer_view_outside_source_buffer`, `test_gltf_hostile_uris_become_export_errors`), `host-tests/test_imported_assets_policy.py::test_gltf_remote_outside_absolute_and_missing_references_are_rejected` |
| T5 | Texto malicioso em relatórios (HTML/PDF) | Escape de todo texto do usuário; CSP restritiva no HTML | `host-tests/test_report_html_render.py::test_all_user_text_is_escaped`, `host-tests/test_report_pdf_bom.py` |
| T6 | `.blend` malformado que trava, derruba ou corrompe o Blender do usuário | Sondagem em **subprocesso** do Blender, com `--factory-startup`, limite de tempo, teto de tamanho e cabeçalho checado antes de abrir; o resultado volta por JSON e nunca contém o caminho absoluto | ver abaixo |

## T6 em detalhe: sondagem de `.blend` em subprocesso

- `catalog_anchor/core/blend_probe.py` (puro, sem `bpy`): monta o comando, checa extensão, tamanho (`max_bytes`) e cabeçalho (`BLENDER`, gzip ou zstd) antes de iniciar qualquer processo. Classifica o resultado em `ok`, `malformed`, `timeout`, `crashed`, `worker_error`, `invalid_input`, `too_large` ou `blender_not_found`.
- `catalog_anchor/adapters/blender/blend_probe_worker.py` roda dentro do Blender e só conta os datablocks. Não altera a cena do processo que chamou.
- Host: `host-tests/test_blend_probe_core.py` (executor injetado, sem Blender).
- Real: `tests/blender/suite_blend_probe.py`, executado no Blender 5.3.1 com `--background --factory-startup`. Casos: arquivo válido, cabeçalho corrompido, truncado, bytes aleatórios, vazio, timeout de 1 ms, executável inexistente, e confirmação de que a cena não mudou. Saída: `CATALOG_ANCHOR_BLEND_PROBE_OK`.

Para rodar a suíte real:

```bash
blender --background --factory-startup --python tests/blender/suite_blend_probe.py
```

## Limites conhecidos

- O subprocesso isola o Blender que chamou a sondagem, mas não é sandbox de sistema. Um `.blend` malicioso pode, em tese, explorar o próprio executável do Blender; a sondagem reduz o dano, não o elimina.
- O timeout padrão é de 120 s. Um arquivo legítimo muito grande pode exceder isso e aparecer como `timeout`; o relatório diz isso e não é falha de integridade.
- T2 depende de permissão para criar links simbólicos; no Windows sem essa permissão o teste de symlink é ignorado, e isso aparece no relatório da suíte.
