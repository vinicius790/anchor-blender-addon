# Licenças de terceiros e referências

Matriz de licença de **cada referência analisada** (P8-1): os 60 compactados e o `Blender.rar` de `Repositórios/`, com SPDX detectado em memória, compatibilidade com o projeto e a regra de não-cópia.

Gerado a partir da leitura em memória dos arquivos `LICENSE`/`COPYING`/`NOTICE` e dos campos de licença dos manifestos (`pyproject.toml`, `package.json`, `blender_manifest.toml`). Nada foi extraído para disco e nenhum código de referência foi executado. Como a detecção é por texto, **a conferência humana do arquivo de licença continua obrigatória antes de qualquer adoção**.

## 1. Regras

1. **Referenciar, não copiar.** Um trecho de código, arquivo, shader, preset, texto ou mídia de referência não entra no projeto. O que pode entrar é a ideia, o padrão de formato ou uma API pública, reimplementada do zero e com comentário de origem (ver P8-3).
2. **Projeto MIT** (`catalog_anchor/blender_manifest.toml`: `SPDX:MIT`). Código GPL, AGPL e LGPL **não** entra no MIT. A questão de relicenciar a extensão que importa `bpy` (P8-2) é decisão do titular e continua bloqueada.
3. **Sem licença detectada = todos os direitos reservados.** Esses repositórios são somente leitura.
4. **Apache-2.0 e BSD/MIT** aceitam reuso com atribuição; se um trecho for copiado, preservar o aviso de copyright e, no Apache-2.0, o `NOTICE`.
5. **Mídia dos vídeos de referência (V1–V3)** e marcas/letras de terceiros não são reutilizáveis; só o padrão de formato (template tutorial, wireframe→render) é adotado.
6. **Pesquisa:** os PDFs de `research/papers/` e o acervo `Blender.rar` são citados como evidência, não redistribuídos como parte do código. Licença de cada artigo: direitos do autor/editor, não verificada offline.

## 2. Totais por família de licença

| Família | Quantidade |
|---|---|
| sem licença detectada | 23 |
| copyleft forte (rede) | 13 |
| permissiva | 12 |
| copyleft fraco | 5 |
| permissiva com NOTICE | 4 |
| copyleft forte | 2 |
| dedicada ao domínio público | 1 |
| não verificada | 1 |

## 3. Matriz por referência

Decisão: **A** adotar ideia/padrão · **R** referência · **D** descartar · **L** somente leitura (nada entra). Itens: ver `PLANO_DESENVOLVIMENTO_CATALOG_ANCHOR.md`, §6.

| Dec. | Referência | SPDX detectado | Arquivo de licença | Família | Compatibilidade e regra | Itens | Entradas do ZIP |
|---|---|---|---|---|---|---|---|
| A | `AI-SKILL-blender-main` | Apache-2.0 | LICENSE, NOTICE | permissiva com NOTICE | compatível; preservar LICENSE e NOTICE se houver trecho copiado | P6-4 | 15096 |
| A | `blender-3d-plugin-main` | LGPL-2.1 | LICENSE, installers/npm/LICENSE | copyleft fraco | não copiar trechos para o MIT; referência de padrão apenas | P2-4, P2-11, P2-13, P3-5 | 175 |
| A | `blender-addon-material-group-expander-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P2-10 | 3 |
| A | `blender-addons-main (2)` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P2-16, P3-3, P4-4, P4-11 | 205 |
| A | `blender-design-plugin-main` | Apache-2.0 | LICENSE, NOTICE | permissiva com NOTICE | compatível; preservar LICENSE e NOTICE se houver trecho copiado | P6-4, P7-1 | 558 |
| A | `blender-dev-tools-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P0-7, P1-11, P5-6 | 89 |
| A | `blender-extensions-main` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P1-3, P5-1 | 12 |
| A | `Blender-Nested-Collection-Addon-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P2-9 | 3 |
| A (estrutura de testes) | `blender-plugin-main` | AGPL-3.0 | LICENSE, docs/maintenance/licence-options.md, scenario/LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P1-4, P6-5 | 1045 |
| A | `blender-tools-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P2-14, P2-15, P3-10 | 9 |
| A | `blender-translations-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P4-6 | 42 |
| A | `Blender.rar` | não verificada (RAR sem leitor em memória) | — | não verificada | tratar como acervo de pesquisa; nenhum trecho entra no código | P9-1 a P9-6 | erro: nao_lido (formato sem leitor em memoria) |
| A | `blender_apply_all_modifiers-master` | LGPL-2.1 | LICENSE | copyleft fraco | não copiar trechos para o MIT; referência de padrão apenas | P2-7 | 10 |
| A | `blender_vertex_traversal-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P2-12 | 3 |
| A | `Blendkeep-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P3-9, P4-5 | 55 |
| A | `CarnivoresIO-main` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P1-6, P3-1, P7-9 | 69 |
| A | `Custom-Object-Property-Manager-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P2-6 | 10 |
| A | `fbx-shapekey-inbetween-docs-master` | LGPL-2.1 | LICENSE | copyleft fraco | não copiar trechos para o MIT; referência de padrão apenas | P1-8, P2-8, P7-9 | 20 |
| A | `FrameFlow-Blender-Beta-main` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P4-7 | 15 |
| A | `fusion-to-blender-bridge-main` | AGPL-3.0 | LICENSE, NOTICE, blender_addon/libs/websockets/LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P3-7, P5-3, P8-2, P8-7 | 112 |
| A | `github-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P0-4, P8-4 | 3 |
| A | `ichno-main` | AGPL-3.0 | LICENSE, ichno/LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P4-1, P4-6, P4-8, P8-5 | 56 |
| A | `io_scene_obj_modelio-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P2-10, P3-2 | 5 |
| A | `kitsu-master` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P6-1 | 474 |
| A (com ressalvas) | `mcpbb-master` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P6-3, P8-7 | 4 |
| A | `Render-Alert-main` | GPL-3.0 | LICENSE | copyleft forte | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P4-2, P8-6 | 12 |
| A | `runner-images-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P1-1, P1-10 | 4 |
| A | `T1nkR-Mesh-Name-Synchronizer-master` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P2-5 | 11 |
| A | `UVRectifier-main` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P2-1, P2-2 | 17 |
| A | `VersionedSaveAdd-on-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P4-5 | 3 |
| A | `zou-master` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P6-1 | 545 |
| R | `arch_generator-main` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P7-8 | 17 |
| R | `blender-addons-contrib-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | legado | 147 |
| R | `blender-addons-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | UI de menus | 4 |
| R | `blender-main` | GPL-2.0 | COPYING, assets/LICENSE, extern/cuew/LICENSE | copyleft forte | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P1-2, P1-12, P5-3, P8-2 | 21126 |
| R | `BlenderFAQ-main` | CC0-1.0 | LICENSE | dedicada ao domínio público | compatível; atribuição recomendada | P7-9 | 8 |
| R | `Blendkit-main` | LGPL-2.1 | LICENSE | copyleft fraco | não copiar trechos para o MIT; referência de padrão apenas | P6-2, P8-6 | 300 |
| R | `cycles-main` | Apache-2.0 | LICENSE, third_party/cuew/LICENSE, third_party/hipew/LICENSE | permissiva com NOTICE | compatível; preservar LICENSE e NOTICE se houver trecho copiado | P3-2, P9-2 | 1044 |
| R | `EasyOps-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P3-8, P6-7 | 19 |
| R | `gitea-ci` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P1-10 | 24 |
| R | `matrix.to-main` | Apache-2.0 | LICENSE | permissiva com NOTICE | compatível; preservar LICENSE e NOTICE se houver trecho copiado | docs, P6-8 | 94 |
| R | `mediawiki-bootstrap-master` | LGPL-2.1 | LICENSE.txt | copyleft fraco | não copiar trechos para o MIT; referência de padrão apenas | docs, P6-8 | 15 |
| R | `nopaste-master` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | docs, P6-8 | 13 |
| R | `saleor-dashboard-main` | BSD-3-Clause | LICENSE | permissiva | compatível; manter o aviso e não usar o nome dos autores para endosso | P3-4 | 2753 |
| R | `saleor-main` | BSD-3-Clause | LICENSE | permissiva | compatível; manter o aviso e não usar o nome dos autores para endosso | P3-4 | 2461 |
| R | `SpinnyWheels-main` | AGPL-3.0 | LICENSE | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P4-10 | 3 |
| R | `the-hijacker-blender-addon-main` | AGPL-3.0 | LICENSE, NOTICE.md | copyleft forte (rede) | nenhum trecho no MIT; só ideia, padrão ou API pública reimplementada do zero | P6-6, P7-6 | 685 |
| L | `B3D-Full-Sonic-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P8-3 | 2 |
| L | `blender-3d-creator-workstation-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | P8-3 | 13 |
| L | `blender-addons-main (1)` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P8-3 | 6 |
| L | `Blender-Full-Version-Desktop-main` | nenhuma: LICENSE.MD é página de download, não licença | LICENSE.MD | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P8-3 | 1 |
| L | `blender-pro-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P8-3 | 6 |
| L | `cad-3d-engineering-suite-autodesk-2026-autocad-revit-bebalin-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P8-3 | 6 |
| L | `cad-3d-engineering-suite-maxon-cinema-4d-2026-leverin-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P8-3 | 6 |
| L | `cinema-hd-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | P8-3 | 6 |
| D | `BlenderKit-Downloader-main` | MIT | LICENSE | permissiva | compatível com o MIT do projeto; citar o aviso de copyright se houver trecho | — | 3 |
| D | `element-web-ci` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | — | 4 |
| D | `hedgedoc-ci` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | — | 7 |
| D | `penpot-ci` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | — | 6 |
| D | `saleor-email-templates-master` | BSD-3-Clause (campo do manifesto) | — | permissiva | compatível; manter o aviso e não usar o nome dos autores para endosso | — | 50 |
| D | `saleor-vatrc-main` | nenhuma (sem arquivo LICENSE) | — | sem licença detectada | todos os direitos reservados: só leitura, nenhum trecho | — | 9 |

## 4. Casos que exigem atenção

- **`fusion-to-blender-bridge-main`** (A, P8-2): o `NOTICE` declara que o uso de `bpy` torna a extensão derivada de GPL; por isso o projeto não copia código dela e a decisão de licença segue em aberto.
- **`blender-main`** (R): o Blender é GPL-2.0 (`doc/license/GPL-license.txt`, versão 2); a API Python é referenciada, não copiada.
- **`cycles-main`** (R): Apache-2.0 (`LICENSE`), com `third_party/cuew` sob licença própria.
- **`mcpbb-master`** (A com ressalvas, P6-3/P8-7): sem `LICENSE` no ZIP; só o padrão de servidor MCP stdio é usado, reimplementado. Não há reuso de código.
- **Sete repositórios com páginas `index.html` de risco** (`blender-pro`, `cinema-hd`, `B3D-Full-Sonic`, `Blender-Full-Version-Desktop`, `blender-3d-creator-workstation`, `blender-addons-main (1)`, `cad-3d-engineering-suite-*`): decisão **L** (ver nota em `PLANO_DESENVOLVIMENTO_CATALOG_ANCHOR.md`, §0). Nenhum script, binário ou comando deles entra no projeto, nem é executado.
- **`Blender.rar`** (A, pesquisa): 11,5 MB; sem `unrar` neste ambiente, o conteúdo não foi lido em memória e a licença do conteúdo permanece não verificada. Não entra em release.

## 5. Fora da varredura de ZIP

- **Vídeos V1, V2 e V3** (pasta `Referências/`): direitos do autor original. Só o padrão de formato é adotado (regra 5).
- **`research/papers/acceleration-of-blender-cycles-path-tracing-2015.pdf`**: artigo com direitos do autor/editor; usado como citação (P9-2). Os 11 PDFs idênticos de `Super_Acervo_1000` foram marcados como rotulados errado (P9-7) e não são evidência.

## 6. Como verificar uma nova referência

1. Localizar `LICENSE`, `COPYING` ou `NOTICE` na raiz e nos campos de licença do manifesto.
2. Registrar SPDX, arquivo, data e versão em uma nova linha desta matriz.
3. Se a família for copyleft forte ou sem licença, a decisão é **R** ou **L**: nada de código entra.
4. Se houver trecho a copiar, parar e registrar a decisão em `docs/DECISOES_TECNICAS.md` antes do commit.

