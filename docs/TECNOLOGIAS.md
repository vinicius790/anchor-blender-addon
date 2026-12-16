# Tecnologias, formatos e compatibilidade

## Runtime

| Componente | Tecnologia | Uso |
|---|---|---|
| DCC | Blender | Cena, objetos, materiais, Collections, UI e exportadores |
| Integração | Python + `bpy` | Coleta de dados, seleção, operadores e arquivos |
| Domínio | Python padrão | Regras, profiles, paths, manifest, migração e resultados |
| FBX | `bpy.ops.export_scene.fbx` | Fluxos Unreal/Unity e outros consumidores FBX |
| glTF/GLB | `bpy.ops.export_scene.gltf` | Godot, Web e opção de Unity com importador |
| OBJ/MTL | `bpy.ops.wm.obj_export` | Intercâmbio simples (verificação estrutural local) |
| USD/USDA/USDC/USDZ | `bpy.ops.wm.usd_export` | Pipelines USD (verificação estrutural local, sem OpenUSD) |
| gltfpack (opcional) | Executável externo (meshoptimizer) | Compressão meshopt/KTX2 de GLB; nunca embutido nem baixado |
| Manifesto | JSON + JSON Schema Draft 2020-12 (v3.1) | Rastreabilidade de conteúdo, opções e hashes |
| Configuração | TOML (`catalog_anchor.toml`) + presets JSON + JSON Schema | Orçamentos e grupos de regras por projeto |
| Testes | pytest | Núcleo e contratos fora do Blender |
| Integração | Blender headless | Registro real e exportações reais |
| Conformidade glTF | Khronos glTF Validator | Verificação externa integral do padrão |

O add-on não depende de bibliotecas Python de engine em runtime. Ferramentas adicionais são opcionais e executadas fora da extensão.

## Perfis de destino

- **Unreal:** FBX. O perfil define parâmetros de exportação e identifica convenções UCX/UBX/USP/UCP, LOD e sockets por nome. Não garante importação com as configurações de qualquer projeto Unreal.
- **Unity:** FBX por padrão. GLB/glTF pode ser escolhido onde o perfil permite, mas depende de um importador como glTFast no projeto Unity; o Catalog Anchor não instala pacotes.
- **Godot:** GLB por padrão e glTF separado opcional. O arquivo obedece ao espaço glTF 2.0; o importador Godot e configurações da cena ainda devem ser verificados.
- **Web:** GLB padrão e glTF separado opcional; extensões e recursos referenciados dependem do runtime consumidor.
- **Mobile e `web_product`:** perfis de orçamento (GLB) para dispositivos móveis e visualizador de produto; os limites são pontos de partida configuráveis, não requisitos de plataforma.

## Coordenadas e unidades

O snapshot distingue coordenadas da cena e do arquivo. A especificação glTF 2.0 usa sistema destro, Y-up, +Z-forward e unidades em metros. Não confundir a frente do asset com a direção de câmera do Godot ou com o eixo frontal de uma cena Blender.

Para FBX, o perfil passa os parâmetros `axis_forward` e `axis_up` ao operador; os importadores Unreal/Unity podem aplicar conversões adicionais. Qualquer preset final deve ser testado com um asset de orientação conhecida.

## Versões Blender

O manifesto preserva `blender_version_min = 4.2.0` por compatibilidade histórica, sem afirmar que essa versão ou versões posteriores foram validadas pelo Catalog Anchor. Use a CLI oficial de Extensions e `tests/blender/run_suite.py` em cada versão pretendida. Para manutenção, priorize linhas LTS suportadas e a versão estável atual conforme a política oficial do Blender; fixe a matriz a partir de execuções reais, não de suposições.

A documentação oficial consultada no planejamento identifica Blender 5.2 LTS com suporte estendido até julho de 2028, e a linha 5.3 já consta nas release notes de 2026. A compatibilidade do add-on nessas versões continua dependendo dos testes do projeto. Fontes: [Blender Release Notes](https://developer.blender.org/docs/release_notes/) e [Blender 5.2 LTS](https://www.blender.org/download/lts/).

## Exportadores e validação

- FBX: o wrapper confirma retorno `FINISHED`, arquivo, cabeçalho binário/ASCII reconhecível e SHA-256; isso não é parser integral de FBX.
- glTF/GLB: o preflight interno verifica cabeçalho/chunks, JSON v2, buffers, bufferViews, accessors e referências locais. Para conformidade integral, use o [Khronos glTF Validator](https://github.com/KhronosGroup/glTF-Validator) com os recursos referenciados.
- OBJ/USD: o wrapper confirma `FINISHED`, sintaxe, índices, MTL/texturas ou camadas referenciadas e confinamento de caminhos; não substitui importação em DCC/engine nem OpenUSD.
- Importação em engine: sempre deve ser testada no projeto/versão consumidor, com materiais, texturas, escalas, transforms, hierarquia, colisões, LODs, sockets e animações.

## Blender Extensions e distribuição

O repositório contém `blender_manifest.toml` (permissões `files` e `network` declaradas; rede só nas integrações opt-in). `tools/pack_extension.py` gera ZIP local reprodutível com manifesto e `__init__.py` no nível raiz, incluindo `presets/`, `schemas/` e `LICENSE` e sem caches; `tools/build_wheel.py` gera o wheel offline com o mesmo conteúdo. `tools/blender_extension.py` usa a CLI oficial (`extension validate` e `extension build`) quando o executável está disponível. Consulte [Blender Extensions](https://docs.blender.org/manual/en/latest/advanced/extensions/) para o fluxo oficial de validação e build.

A licença MIT original foi mantida. A política de licença do canal oficial de distribuição deve ser conciliada com todos os titulares antes de publicar; não altere a licença automaticamente.

## Ferramentas de qualidade

- `pytest`: suíte host.
- `coverage`: cobertura de host e visualização das áreas sem execução runtime.
- `ruff`: lint opcional configurado em `pyproject.toml` (não foi executado quando o binário não estava instalado).
- `mypy` e `codespell`: verificações opcionais do gate (`not_available` quando ausentes).
- `check_release`, `sbom` e `build_extension_repo`: auditoria de pacote, SBOM CycloneDX 1.5 e `index.json` de repositório de extensões, todos offline.
- `blender --background`: smoke/integration real.
- Khronos glTF Validator: conformidade externa.
- GitHub Actions: matriz Python host; não simula Blender nem engine.
