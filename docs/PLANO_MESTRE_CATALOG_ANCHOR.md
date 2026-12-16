# PLANO MESTRE — AUDITORIA, PESQUISA E EVOLUÇÃO DO CATALOG ANCHOR BLENDER ADD-ON

**Documento:** `PLANO_MESTRE_CATALOG_ANCHOR.md`  
**Data da análise:** 7 de dezembro de 2026  
**Projeto analisado:** Catalog Anchor Blender Add-on 0.1.0  
**Escopo desta etapa:** auditoria técnica, pesquisa externa, decisões arquiteturais e planejamento.  
**Implementação no projeto:** nenhuma. Os arquivos originais não foram modificados.

---

## 1. Resumo executivo

O **Catalog Anchor** é um add-on Python para Blender que pretende padronizar, validar, preparar e exportar ativos 3D para diferentes destinos — Unreal Engine, Unity, Godot e aplicações Web — acompanhados por um manifesto JSON que descreve os ativos exportados.

A proposta é coerente e tem uma boa decisão arquitetural inicial: separar um núcleo de regras independente de `bpy` das camadas que interagem com a API do Blender. Essa separação facilita testes rápidos, reduz acoplamento e cria uma base adequada para acrescentar perfis de exportação por engine.

Entretanto, o código atual deve ser classificado como **MVP de validação e protótipo de integração**, não como pipeline de produção concluído. O núcleo de validação e a representação de manifestos estão parcialmente implementados e possuem testes de host. Os exportadores ainda não garantem que um arquivo real foi produzido corretamente: o caminho glTF pode gerar um placeholder vazio quando ocorre uma exceção, enquanto o fallback FBX pode gerar um arquivo `.fbx.stub`. O projeto não foi executado dentro do Blender nesta auditoria e não foi testado por importação nas engines de destino.

### Principais conclusões

1. **Manter a separação do núcleo (`core/`) em relação ao Blender (`bpy`).** É um dos pontos mais valiosos da arquitetura e deve orientar a evolução.
2. **Não anunciar os exportadores atuais como produção.** É necessário substituir o comportamento de fallback por resultados tipados, verificação real de saída e falhas explícitas.
3. **Unificar as regras de nomenclatura.** Há duas implementações distintas, com convenções diferentes; a implementação de `core/` é a utilizada pelo fluxo principal.
4. **Rever o contrato de manifesto.** O código atualmente identifica qualquer objeto `EMPTY` como socket, sem exigir a convenção `SOCKET_` nem validar sua relação com o mesh.
5. **Corrigir a segurança e a consistência da exportação.** O nome de saída precisa ser sanitizado e confinado ao diretório de destino; o manifesto não deve declarar um export concluído antes de o arquivo real ser validado.
6. **Modernizar a estratégia de compatibilidade.** O mínimo declarado, Blender 4.2, já encerrou seu período de suporte. A linha recomendada para uma evolução sustentável é validar primeiro em Blender 4.5 LTS e 5.2 LTS, com smoke tests em 5.3 estável.
7. **Tratar cada engine como um perfil explícito.** Unreal, Unity, Godot e Web não devem compartilhar pressupostos de nomes, coordenadas, formatos, sockets ou dependências sem uma camada de configuração própria.
8. **Preservar a licença MIT atual.** A política da plataforma oficial de extensões do Blender exige GPL-3.0-or-later para add-ons. Enquanto a licença do projeto permanecer MIT, a distribuição fora dessa plataforma é o caminho direto; qualquer relicenciamento ou licença adicional depende dos titulares dos direitos.

### Estado real resumido

| Área | Estado observado | Confiança da conclusão |
|---|---|---|
| Núcleo de nomenclatura e regras | Implementado parcialmente e coberto por testes de host | Alta |
| Coleta de dados da cena | Implementação com `bpy`, sem teste dentro do Blender | Alta quanto ao código; não verificado em execução |
| Relatórios | Implementados como estruturas Python/JSON | Alta |
| Manifesto | Implementado em versão inicial; sem contrato completo de produção | Alta |
| Exportação glTF | Integração tentada com operador do Blender; fallback placeholder | Alta quanto ao fluxo do código; sem export real verificado |
| Exportação FBX | Integração tentada com operador do Blender; fallback `.stub` | Alta quanto ao fluxo do código; sem export real verificado |
| Interface Blender | Painel e operadores presentes; não carregados no Blender nesta auditoria | Alta quanto à presença do código |
| Integração Unreal/Unity/Godot/Web | Planejada por formato e convenções; não há importação em engine verificada | Alta |
| Automação CI | Não foi encontrado workflow de CI no projeto analisado | Alta |
| Testes | 21 testes de host aprovados; sem testes de integração no Blender ou engines | Alta |
| Distribuição | Empacotador customizado presente; validação oficial Blender não executada | Alta |

---

## 2. Escopo, método e limites da auditoria

### 2.1 Escopo executado

A análise abrangeu a árvore do projeto disponível no ambiente de trabalho desta sessão, incluindo:

- pacote `catalog_anchor/` e seus subpacotes;
- documentação Markdown;
- testes automatizados;
- exemplos JSON e fixtures;
- `pyproject.toml`, manifesto TOML, licença e arquivos de configuração;
- ferramentas de desenvolvimento e empacotamento;
- metadados e listagem do arquivo `Projeto.rar`.

Também foram executados os testes de host disponíveis e verificações estáticas de sintaxe, JSON, TOML e estrutura do pacote. A pesquisa externa priorizou documentação oficial do Blender, Unreal Engine, Godot, Unity, Khronos e código-fonte de projetos relacionados.

### 2.2 Resultados de execução

| Verificação | Resultado | Interpretação |
|---|---|---|
| `pytest -q` | **21/21 aprovados** | Os testes existentes de host passaram no Python disponível |
| Python do ambiente | 3.13.5 | Não representa automaticamente o Python embutido em cada versão do Blender |
| Parsing AST dos arquivos Python | 28 arquivos analisados sem erro de sintaxe | Confirma sintaxe; não confirma imports, registro ou execução no Blender |
| Exemplos JSON | 3/3 válidos | Confirma sintaxe JSON, não validade semântica integral do manifesto |
| `blender_manifest.toml` | TOML válido | Não substitui a validação oficial com o Blender |
| Empacotamento customizado | ZIP de 15.808 bytes, com 20 entradas | Confirma estrutura do ZIP criado pela ferramenta do projeto, não sua instalação ou validação oficial |
| Blender instalado | Não encontrado | Nenhum teste real com `bpy` pôde ser executado |
| Unreal Editor, Unity e Godot | Não encontrados | Nenhum teste de importação nas engines pôde ser executado |
| Arquivos `.blend` de teste | Não encontrados | Não há cenas de integração incluídas no pacote analisado |
| Workflow CI | Não encontrado | Não há automação de CI visível no projeto analisado |

**Limite de verificação do arquivo compactado:** a inspeção foi realizada na árvore de projeto disponibilizada no ambiente e confrontada com a listagem do arquivo RAR, que indicou 44 entradas de arquivo. Como não havia backend de extração RAR operacional para realizar uma segunda extração limpa e comparação byte a byte, este documento não afirma que houve uma verificação criptográfica de identidade entre cada membro do RAR e a árvore examinada. Essa limitação não invalida os testes executados sobre a árvore disponível, mas deve ser considerada em uma auditoria de proveniência mais rigorosa.

### 2.3 O que os 21 testes comprovam — e o que não comprovam

Os testes cobrem o núcleo Python, regras, convenções, relatórios, manifestos, estrutura do repositório e caminhos de exportação simulados. Eles demonstram que os casos previstos pelos testes passam no ambiente Python utilizado.

Eles **não** demonstram:

- que o add-on registra corretamente no Blender;
- que os painéis e operadores funcionam em contexto real;
- que `bpy.ops.export_scene.gltf` e `bpy.ops.export_scene.fbx` concluem a operação;
- que os arquivos gerados são válidos e completos;
- que sockets, colisões, LODs, materiais e transforms chegam corretamente às engines;
- que a extensão passa pela validação e instalação oficiais do Blender.

Não se deve converter “21 testes de host aprovados” em “add-on validado no Blender” ou “integração com engines aprovada”.

---

## 3. Visão geral e mapa da arquitetura atual

### 3.1 Estrutura observada

```text
Projeto/
├── catalog_anchor/
│   ├── __init__.py
│   ├── blender_manifest.toml
│   ├── core/
│   │   ├── __init__.py
│   │   ├── manifest.py
│   │   ├── naming.py
│   │   ├── report.py
│   │   └── rules.py
│   ├── exporters/
│   │   ├── __init__.py
│   │   ├── fbx_stub.py
│   │   ├── gltf_stub.py
│   │   └── manifest_writer.py
│   ├── operators/
│   │   ├── __init__.py
│   │   ├── export_op.py
│   │   └── validate_op.py
│   ├── sides.py
│   ├── naming.py
│   ├── ui/
│   │   ├── __init__.py
│   │   └── panel.py
│   └── validators/
│       ├── __init__.py
│       └── scene.py
├── docs/
│   ├── ARQUITETURA.md
│   ├── CONVENCOES.md
│   ├── INSTALACAO.md
│   ├── SPEC.md
│   └── TECNOLOGIAS.md
├── examples/
│   ├── expected_manifest_godot.json
│   ├── naming_matrix.json
│   └── scene_facts_fixture.json
├── fixtures/
│   └── vectors.bin
├── host-tests/
│   ├── conftest.py
│   ├── test_export_stubs.py
│   ├── test_layout.py
│   ├── test_manifest.py
│   ├── test_naming.py
│   ├── test_report.py
│   └── test_rules.py
├── tools/
│   ├── dev.py
│   └── pack_extension.py
├── .gitignore
├── CHANGELOG.md
├── LICENSE
├── LIMITATIONS.md
├── README.md
└── pyproject.toml
```

### 3.2 Fluxo de dados atual

O fluxo proposto e parcialmente codificado pode ser resumido assim:

```text
Cena / seleção do Blender
        │
        ▼
validators/scene.py
Coleta dados de objetos e cena via bpy
        │
        ▼
core/rules.py + core/naming.py
Validação de nomes, transforms, UVs e materiais
        │
        ▼
core/report.py
Relatório de erros, avisos e informações
        │
        ├──────────────► operators/validate_op.py
        │                Exibe/guarda relatório no Blender
        ▼
core/manifest.py
Monta manifesto inicial
        │
        ▼
exporters/*_stub.py + manifest_writer.py
Tenta exportar e escreve JSON auxiliar
        │
        ▼
Arquivo para engine (ainda não comprovado em integração)
```

O fluxo conceitual é adequado como ponto de partida. O problema não é a ideia geral, mas a ausência de contratos explícitos entre etapas: a coleta não representa todos os dados necessários, o manifesto não descreve integralmente a operação, e o exportador não fornece uma confirmação confiável de sucesso.

### 3.3 Módulos e responsabilidades

| Arquivo/módulo | Responsabilidade observada | Avaliação |
|---|---|---|
| `core/naming.py` | Classificação e validação principal dos nomes | Preservar e ampliar como fonte única de convenções |
| `core/rules.py` | DTOs de cena/objeto e regras básicas | Boa base; enriquecer fatos e tornar regras configuráveis por perfil |
| `core/report.py` | Estrutura de issues e relatório | Preservar; acrescentar identificadores de regra, contexto e severidade estável |
| `core/manifest.py` | Estrutura inicial do manifesto e formatos por destino | Evoluir com schema versionado e relações explícitas |
| `validators/scene.py` | Coleta de dados reais da cena usando `bpy` | Tornar adaptador fino, testado dentro do Blender |
| `exporters/gltf_stub.py` | Chamada ao exportador glTF e fallback placeholder | Substituir comportamento de produção; placeholder só em teste |
| `exporters/fbx_stub.py` | Chamada ao exportador FBX e fallback `.stub` | Substituir comportamento de produção; stub não pode parecer export real |
| `exporters/manifest_writer.py` | Gravação de JSON | Acrescentar escrita atômica, esquema e integridade |
| `operators/export_op.py` | Orquestra validação, manifesto e exportação | Refatorar em serviço de aplicação + adaptadores e resultado confiável |
| `operators/validate_op.py` | Executa validação e registra relatório em Text datablock | Testar em Blender real e padronizar saída |
| `ui/panel.py` | Painel de ações no N-panel | Evoluir depois de estabilizar contratos e opções |
| `naming.py` (raiz do pacote) | Convenção alternativa de nomes | Código aparentemente legado e divergente; auditar consumidores antes de consolidar/remover |
| `sides.py` | Funções de lado/direção (`side_of`/`flip`) | Sem uso observado no fluxo principal; validar necessidade e testes antes de manter |
| `tools/pack_extension.py` | Cria arquivo ZIP customizado da extensão | Útil para empacotamento local; deve ser complementado pelo CLI oficial do Blender |
| `tools/dev.py` | Tarefas genéricas de build/desenvolvimento | Esclarecer que build Python/wheel não é equivalente a build de extensão Blender |

---

## 4. Auditoria técnica detalhada do estado atual

### 4.1 Núcleo e nomenclatura

`core/naming.py` mantém a lógica principal de classificação, valida prefixos e usa uma ordem de prefixos que evita colisões simples — por exemplo, tratando `SKEL_` antes de `SK_`. O módulo é independente de `bpy`, o que é desejável.

Há, contudo, um segundo módulo em `catalog_anchor/naming.py`, com uma convenção de nome diferente, incluindo sugestões de nomes como `CTRL_C_Hip`. Os testes de nomenclatura importam esse módulo alternativo, enquanto o fluxo principal usa `core.naming`. Isso cria duas fontes potenciais de verdade e pode levar os testes a validar uma convenção diferente daquela utilizada pelo add-on.

**Direção recomendada:** definir uma única especificação de nomenclatura no núcleo. As convenções específicas de engine devem ser perfis ou regras adicionais, sem duplicar a lógica básica. Qualquer módulo legado só deve ser removido depois de confirmar que não é uma API consumida externamente.

O conjunto atual de convenções documentadas inclui prefixos como `SM_`, `SK_`, `SKEL_`, `M_`, `UCX_`, `UBX_` e `SOCKET_`, além de sufixos de LOD. Isso não constitui ainda um contrato completo para cada destino. Unreal, por exemplo, distingue tipos diferentes de colisão e exige relação entre o nome da colisão e o mesh renderizável; sockets também precisam ser vinculados ao asset apropriado.

### 4.2 Regras e coleta de cena

O núcleo de regras trabalha com estruturas `ObjectFact` e `SceneFacts`. Entre as verificações atuais estão:

- validade do nome;
- escala próxima de `(1, 1, 1)` com tolerância;
- rotação diferente de zero como aviso;
- presença de UV em meshes de renderização;
- prefixo `M_` em materiais;
- `unit_scale` positivo;
- aviso para escala de unidade diferente de 1 em determinadas condições de cena métrica;
- verificação simples de eixos esperados.

A base é útil, mas os dados disponíveis ainda são insuficientes para validar um pipeline de produção. Não há representação abrangente de matriz mundial, dimensão, transform herdado por pais, topologia, associação de mesh a colisão, cadeia de LOD, UV ativo, objetos vinculados, unidades convertidas por destino ou dependências de textura.

A validação da escala parece concentrar-se na escala local do objeto. Em cenas com hierarquia, parent transforms ou instâncias, escala local igual a 1 não garante que o transform mundial esteja de acordo com o contrato de exportação. A coleta define eixos de cena como `-Y` e `Z` no fluxo observado, em vez de derivar uma configuração selecionada e validada por perfil.

**Direção recomendada:** o adaptador Blender deve coletar fatos explícitos e neutros; o núcleo deve avaliar regras puras que recebem esses fatos e um perfil de destino. Separar “transform local válido”, “transform mundial válido” e “transform de exportação resultante” evita confundir situações diferentes.

### 4.3 Manifesto JSON

O manifesto atual possui uma identificação de schema (`catalog_anchor.export_manifest/v1`) e enumera destinos como Godot, Unity, Unreal e Web. O mapeamento de formato observado seleciona FBX para Unreal e glTF para os demais destinos.

Há uma boa intenção de registrar meshes, materiais e sockets. Porém, o código classifica todo objeto `EMPTY` como socket, sem exigir um prefixo `SOCKET_` ou verificar que ele está associado a um mesh exportado. Isso pode transformar empties auxiliares, marcadores ou objetos de organização em sockets incorretos.

Também faltam campos importantes para reprodutibilidade, auditoria e futuras versões: perfil utilizado, configurações efetivas do exportador, versão do Blender, versão do add-on, base de coordenadas, unidades finais, relação entre asset e Collection, associação de colisões, cadeia de LOD, textura e referências externas, transform relativo do socket ao pai e resultado efetivo da exportação.

**Direção recomendada:** manter um schema com versão explícita e migrável. O manifesto deve descrever tanto o asset quanto o processo de exportação, sem declarar sucesso antes da validação dos arquivos de saída. Criar JSON Schema e testes de compatibilidade para cada versão do manifesto.

### 4.4 Exportador glTF

`exporters/gltf_stub.py` tenta utilizar `bpy.ops.export_scene.gltf`. Se uma exceção ocorre, o código pode gravar um JSON glTF mínimo e vazio, identificado como placeholder. Esse arquivo é útil para testar o fluxo de escrita, mas não representa o asset modelado nem pode ser considerado export válido para uma engine.

Outro problema é que uma chamada ao operador do Blender pode retornar um conjunto de status como `{'CANCELLED'}` sem necessariamente lançar uma exceção. O fluxo atual precisa verificar o status de retorno e a existência, tamanho e integridade dos artefatos. Não basta a ausência de exceção.

Também é necessário validar arquivos auxiliares de `.gltf` separado (`.bin`, imagens e URIs), referências relativas, texturas e o caso GLB. O projeto deve decidir quando usa `.glb` autocontido e quando oferece `.gltf` separado.

**Direção recomendada:** o exportador de produção deve falhar claramente quando a operação não for concluída. Placeholders devem ficar restritos a testes e ter extensão/formato que não possa ser confundido com arquivo de entrega.

### 4.5 Exportador FBX

`exporters/fbx_stub.py` tenta utilizar `bpy.ops.export_scene.fbx`, com opções iniciais de eixos e escala. Em caso de exceção, cria um marcador `.fbx.stub` e registra um aviso. Assim como no glTF, o retorno do operador e o arquivo produzido precisam ser verificados.

Os parâmetros de eixos usados correspondem a um ponto de partida coerente com a configuração documentada do operador FBX, mas não comprovam que o arquivo é importável pelo Unreal nem que todos os dados foram exportados com a semântica esperada. A exportação precisa tratar seleção, contexto, objetos auxiliares, unidades, transforms, materiais, LOD e colisões por perfil.

**Direção recomendada:** separar o adaptador que chama o operador Blender do perfil Unreal. O perfil deve fornecer opções explícitas e testadas; o resultado deve guardar status, caminho, tamanho, formato, warnings e validações posteriores.

### 4.6 Orquestração do export

`operators/export_op.py` executa validação, grava o manifesto e depois tenta gerar o arquivo binário. Essa ordem pode deixar um manifesto que sugere uma exportação quando o arquivo final falha ou não existe. O fluxo precisa ser transacional do ponto de vista do usuário: staging, exportação, verificação e publicação dos arquivos finais; em caso de falha, registrar o resultado sem deixar um estado de sucesso inconsistente.

O campo de basename participa da construção do caminho de saída. Deve ser sanitizado e confinado ao diretório escolhido. Entradas com `../`, separadores, nomes reservados ou caminhos absolutos não podem permitir que uma exportação escape da pasta configurada.

Também deve existir tratamento explícito para seleção vazia, cancelamento do operador, colisão de nomes de arquivos, sobrescrita, arquivos residuais, exceções parciais e exportação de múltiplos assets.

### 4.7 Interface

O painel no N-panel expõe ações de validação de seleção, validação da cena e exportação por destino. É uma interface mínima adequada para um MVP, mas não apresenta ainda controle claro de diretório, formato, perfil, Collection, dry-run, política de sobrescrita ou relatório consolidado de exportação.

A interface não deve crescer antes da estabilização dos serviços e contratos internos. Depois disso, deve refletir o mesmo modelo de dados utilizado por CLI/headless e testes, evitando que a lógica de negócio fique escondida dentro de classes de UI.

### 4.8 Documentação e artefatos não explicados

- `README.md`, `LIMITATIONS.md` e `docs/ARQUITETURA.md` descrevem o projeto como scaffold/MVP e reconhecem que a integração real com Blender e engines ainda não foi validada. Essa transparência deve ser preservada.
- `docs/SPEC.md` contém título e uma tabela extensa de inteiros/valores hash, mas não oferece uma especificação legível que explique finalidade, formato, origem ou interpretação desses dados.
- `fixtures/vectors.bin` é um arquivo binário de aproximadamente 112 KB sem uso identificado no código ou nos testes analisados.
- Os dois artefatos anteriores devem ter origem e finalidade documentadas antes de serem reaproveitados ou removidos. Não é correto presumir que sejam lixo apenas por não terem referência encontrada.
- `blender_manifest.toml` contém URL de exemplo (`github.com/example/...`) e deve receber os metadados reais antes de uma distribuição pública.
- `docs/TECNOLOGIAS.md` menciona GPL-2.0-or-later como requisito da plataforma oficial; a documentação oficial consultada atualmente indica GPL-3.0-or-later para add-ons. A documentação do projeto está desatualizada nesse ponto.

### 4.9 Testes existentes: qualidade e lacunas

Os 21 testes passaram, mas há oportunidades de melhorar a qualidade dos próprios testes:

- `test_layout.py` contém uma asserção tautológica equivalente a `assert not path.exists() or True`, que nunca falha e não protege contra regressões.
- `conftest.py` contém uma função `_real_import` não utilizada; o comentário sugere um mecanismo de interceptação de import, mas esse mecanismo não ocorre na prática.
- os testes de exportação exercitam caminhos simulados, não o operador real do Blender;
- não há `.blend` de referência, teste de registro/desregistro do add-on ou execução headless;
- não há verificação automatizada dos artefatos por um validador independente de glTF;
- não há validação real de importação no Unreal, Unity ou Godot.

Essas lacunas não invalidam os testes de host, mas limitam as conclusões que podem ser tiradas deles.

---

## 5. Pesquisa externa e referências técnicas

A pesquisa abaixo prioriza documentação oficial e código-fonte original. A situação e as versões foram verificadas em **7 de dezembro de 2026**; links e páginas podem mudar depois dessa data. A classificação “referência” significa que o material ajuda a orientar decisões, não que o Catalog Anchor deva importar ou copiar código automaticamente.

### 5.1 Blender: versão, API e distribuição

#### Ciclo de suporte e matriz recomendada

A página oficial indica que o suporte do **Blender 4.2 LTS terminou em julho de 2026**. O Blender 4.5 LTS segue suportado até julho de 2027, e o Blender 5.2 LTS até julho de 2028. A linha estável 5.3 foi publicada em novembro de 2026.

Isso torna inadequado tratar “Blender 4.2+” como declaração suficiente de compatibilidade de longo prazo. A recomendação para desenvolvimento é:

- **Matriz primária:** Blender 4.5 LTS e 5.2 LTS;
- **Smoke test da versão estável:** Blender 5.3;
- **Compatibilidade com 4.2:** somente se houver necessidade concreta de atender instalações antigas e se os testes forem adicionados; não deve ser presumida.

O `bpy` é vinculado à versão do Blender que o fornece. O Python 3.13.5 usado nos testes desta auditoria não substitui o runtime embarcado em cada binário Blender. O add-on deve evitar dependências externas em runtime sempre que possível e testar no Python que acompanha cada versão suportada.

#### API e operadores

Os operadores Blender são sensíveis ao contexto e têm status de execução. A integração deve validar o contexto, usar `poll()` quando aplicável e inspecionar o conjunto retornado (`FINISHED`, `CANCELLED`, entre outros), além de confirmar os arquivos produzidos. A documentação de gotchas e da API de operadores é especialmente relevante para evitar falsos sucessos.

#### Extensões oficiais e manifesto

O sistema moderno de extensões usa `blender_manifest.toml` e comandos próprios de validação e build. O projeto já contém um manifesto, mas o ZIP customizado de `tools/pack_extension.py` não substitui a validação oficial.

Há uma questão de licença que precisa ser tratada antes de publicar na plataforma oficial: a política atual exige **GPL-3.0-or-later** para add-ons. O projeto está sob MIT. Este plano **não autoriza nem recomenda alterar unilateralmente a licença**. Mantendo MIT, deve-se planejar distribuição fora da plataforma oficial, ou obter orientação e autorização dos titulares dos direitos para uma estratégia jurídica de relicenciamento/licença adicional. O fato de MIT ser uma licença permissiva não elimina a exigência contratual específica da plataforma.

**Fontes oficiais:**

- Blender 4.2 LTS — suporte encerrado: https://www.blender.org/download/lts/4-2/
- Blender 4.5: https://www.blender.org/releases/4-5/
- Blender 5.2 LTS: https://www.blender.org/releases/5-2/
- Blender 5.3: https://www.blender.org/releases/5-3/
- Manifesto de extensão: https://docs.blender.org/manual/en/5.2/advanced/extensions/getting_started.html
- Licenças para extensões: https://docs.blender.org/manual/en/5.2/advanced/extensions/licenses.html
- CLI de extensões: https://docs.blender.org/manual/en/5.2/advanced/command_line/extension_arguments.html
- Template oficial TOML: https://github.com/blender/blender/blob/main/scripts/templates_toml/blender_manifest.toml
- Gotchas de operadores: https://docs.blender.org/api/main/info_gotchas_operators.html
- API `bpy.ops`: https://docs.blender.org/api/current/bpy.ops.html
- Exportador FBX: https://docs.blender.org/api/current/bpy.ops.export_scene.html
- Python distribuído com Blender: https://docs.blender.org/manual/en/5.2/advanced/command_line/arguments.html

### 5.2 Unreal Engine 5

O pipeline FBX do Unreal documenta convenções para colisões customizadas, múltiplos UVs, LODs, smoothing groups, vertex colors e sockets. Os nomes de colisão precisam se relacionar ao mesh renderizável; há prefixos diferentes para geometrias do tipo box, capsule, sphere e convex. Para múltiplas peças de colisão, sufixos numerados podem ser usados. Sockets seguem uma convenção associada ao nome do mesh.

Consequências para o Catalog Anchor:

- não basta validar se o objeto começa com `UCX_` ou `UBX_`; é preciso verificar a relação com o mesh alvo;
- o perfil deve contemplar os tipos de colisão reconhecidos pelo destino, sem assumir que todo volume auxiliar é uma colisão;
- a cadeia de LOD deve compartilhar convenções, pivô e alinhamento apropriados;
- os sockets devem ter associação inequívoca com o mesh e transforms coerentes;
- o export por Collection deve evitar agrupar assets independentes em um único FBX quando isso quebrar a importação de mesh + sockets;
- a versão de FBX e as opções de export devem ser explícitas e testadas.

A documentação versionada consultada para FBX foi a do Unreal Engine 5.9. A compatibilidade de importação deve ser verificada na versão concreta do Unreal usada pelos usuários do add-on; uma página de documentação não substitui teste de importação.

**Referências:**

- FBX Static Mesh Pipeline: https://dev.epicgames.com/documentation/unreal-engine/fbx-static-mesh-pipeline-in-unreal-engine
- Epic Games Blender Tools (Send to Unreal): https://github.com/EpicGames/BlenderTools
- Releases de Blender Tools: https://github.com/EpicGames/BlenderTools/releases

O repositório `EpicGames/BlenderTools` é uma referência útil de fluxo entre Blender e Unreal, mas seu release visível de Send to Unreal é antigo em relação às versões Blender/Unreal atuais. Deve ser usado como referência de conceitos e UX, não como prova de compatibilidade com Blender 5.x nem como dependência automática.

### 5.3 Unity

O projeto atual mapeia Unity para glTF. Esse caminho pode funcionar, mas **não se deve assumir que toda instalação Unity importa glTF nativamente sem dependência adicional**. O pacote `com.unity.cloud.gltfast`, mantido sob a organização Unity Technologies, é uma opção concreta para importar e utilizar glTF/GLB. Deve ser declarado como pré-requisito do fluxo Unity quando esse for o formato escolhido.

Também vale oferecer um caminho FBX quando fizer sentido aproveitar o importador nativo de modelos do Unity. A escolha entre FBX e glTF deve ser um preset explícito, acompanhado por documentação de compatibilidade, materiais, animações e limitações.

**Referência:** https://github.com/Unity-Technologies/com.unity.cloud.gltfast

Não incorporar o pacote Unity ao add-on Blender. Ele pertence ao projeto consumidor Unity, não ao runtime do Catalog Anchor.

### 5.4 Godot

A documentação oficial do Godot recomenda glTF 2.0 para cenas e ativos 3D e aceita `.gltf` e `.glb`. O fluxo de arquivos `.blend` pode acionar o Blender para exportação intermediária; FBX também é suportado por meio de biblioteca de importação própria do Godot.

Para o Catalog Anchor, **GLB é um bom formato padrão para entrega de asset autocontido**, enquanto `.gltf` separado pode ser oferecido quando o pipeline precisar de arquivos de textura/binário independentes ou inspeção textual. Deve-se verificar o import real na versão Godot escolhida.

**Referências:**

- Importação de arquivos 3D: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/index.html
- Importação de cenas e formatos: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/available_formats.html

### 5.5 Web e visualizadores 3D

Para aplicações Web, glTF 2.0/GLB é uma escolha interoperável. Three.js fornece `GLTFLoader` e documenta extensões que podem ser utilizadas, como Draco, KTX2 e Meshopt, de acordo com a configuração do runtime.

A recomendação é começar pelo subconjunto principal e interoperável do glTF. Compressão e extensões devem ser opt-in e acompanhadas por um perfil de compatibilidade do visualizador final. Um arquivo que depende de Draco, por exemplo, exige que o runtime Web carregue o decoder correspondente.

**Referência:** https://threejs.org/docs/pages/GLTFLoader.html

### 5.6 Khronos: especificação e validação glTF

O Khronos mantém o validador oficial `glTF-Validator`, capaz de examinar arquivos glTF 2.0 e GLB, incluindo estrutura JSON, accessors, buffers e referências internas. É uma ferramenta muito adequada para CI e para a etapa de pós-exportação.

A coleção Khronos glTF Sample Assets pode fornecer modelos de referência para testes, mas as licenças variam por asset. O projeto deve registrar a licença de cada fixture antes de redistribuí-la.

O exporter Blender oficial mantido pelo Khronos também é uma referência importante para o padrão de testes de exportação: exportar cenas conhecidas, executar o validador e comparar resultados de round-trip quando possível. A recomendação é usar os operadores integrados do Blender, não copiar ou embutir o exporter inteiro no add-on.

**Referências:**

- glTF Validator: https://github.com/KhronosGroup/glTF-Validator
- glTF Sample Assets: https://github.com/KhronosGroup/glTF-Sample-Assets
- Blender glTF I/O: https://github.com/KhronosGroup/glTF-Blender-IO
- Especificação glTF: https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html

### 5.7 Projetos e ferramentas semelhantes

| Projeto/recurso | Finalidade e tecnologia | Relação com Catalog Anchor | Licença/manutenção e cautelas |
|---|---|---|---|
| `EpicGames/BlenderTools` | Ferramentas Blender↔Unreal, incluindo Send to Unreal | Referência direta para fluxo Unreal, organização e UX | MIT; releases visíveis de Send to Unreal são antigos; validar compatibilidade atual antes de qualquer reutilização |
| `stom66/blender-asset-exporter` | Exportação em lote de assets/Collections para FBX e glTF/GLB, com presets | Referência direta para batch export e presets | GPL-3; projeto de pequena adoção; não copiar código para o projeto MIT sem análise/licença explícita |
| `ulasozguler/batch-unity-export` | Exportação em lote FBX orientada ao Unity | Referência para organização de export por objeto/Collection/Scene | MIT, mas repositório pequeno; usar como inspiração e não como prova de robustez |
| Blender Studio Asset Pipeline | Gerenciamento de assets, task layers, ownership e publicação entre artistas | Referência indireta para estados de asset, publicação e rastreabilidade | Ferramenta de produção mais ampla; não é substituto do exporter multi-engine |
| Khronos glTF Blender I/O | Exportador/importador glTF integrado ao ecossistema Blender | Referência técnica para export e qualidade de interoperabilidade | Apache-2.0 no repositório; preferir API integrada do Blender a vendoring |
| Khronos glTF Validator | Validação independente dos artefatos | Ferramenta recomendada para CI e pós-export | Projeto Khronos; integrar como ferramenta externa opcional/de desenvolvimento |
| `semagnum/addon_testing` | Exemplo de execução de testes de add-ons dentro do Blender | Referência para harness headless | GPL-3; adoção limitada; usar conceito de execução no Blender, sem assumir dependência |

**Links:**

- https://github.com/EpicGames/BlenderTools
- https://github.com/stom66/blender-asset-exporter
- https://github.com/ulasozguler/batch-unity-export
- https://studio.blender.org/tools/addons/asset_pipeline
- https://github.com/KhronosGroup/glTF-Blender-IO
- https://github.com/KhronosGroup/glTF-Validator
- https://github.com/semagnum/addon_testing

### 5.8 Seleção de dependências

A melhor estratégia é **minimizar dependências em runtime**. O add-on deve depender principalmente de:

- Python e bibliotecas padrão compatíveis com o runtime do Blender;
- `bpy` fornecido pelo Blender;
- operadores de exportação oficialmente disponíveis na instalação;
- ferramentas externas apenas para desenvolvimento/CI (pytest, Ruff, validador Khronos, utilitários de comparação).

Pacotes específicos de Unity ou Web pertencem ao projeto consumidor. Não devem ser instalados dentro do Blender sem uma necessidade comprovada.

---

## 6. Oportunidades de aperfeiçoamento e decisões recomendadas

### 6.1 Contratos explícitos entre etapas

Introduzir objetos de domínio simples e tipados, independentes de `bpy`:

- `SceneSnapshot` ou `SceneFacts`: fatos coletados da cena;
- `TargetProfile`: convenções, formato, eixos, unidades e capacidades do destino;
- `ValidationReport`: resultado de regras com identificador estável;
- `ExportRequest`: origem, seleção/Collection, destino, perfil, formato e opções;
- `ExportResult`: status, arquivos produzidos, manifesto, avisos, erros e validações.

O núcleo não deve importar `bpy`. A camada Blender coleta e executa. O serviço de aplicação coordena. Os perfis descrevem diferenças de engine. Isso conserva a arquitetura atual e a torna mais explícita.

### 6.2 Perfis por destino

Evitar `if target == ...` espalhado pelo código. Cada perfil deve definir, no mínimo:

- formatos suportados e formato padrão;
- unidades e base de coordenadas;
- convenções de naming;
- regras de mesh renderizável, colisão, LOD e sockets;
- opções de exportação;
- dependências no lado da engine;
- extensões glTF permitidas;
- limitações conhecidas;
- versão ou intervalo de versões validado.

Os perfis não devem prometer uma compatibilidade que não tenha sido testada.

### 6.3 Exportação confiável e transacional

O exportador de produção deve seguir este fluxo:

1. validar a solicitação e o diretório;
2. construir o conjunto de objetos e dependências;
3. executar preflight do perfil;
4. exportar para uma pasta temporária/staging;
5. verificar status do operador e existência dos arquivos;
6. validar estrutura e referências dos formatos;
7. construir o manifesto com resultado real;
8. gravar JSON atomicamente;
9. publicar os arquivos finais sem deixar estado parcial inconsistente;
10. retornar `ExportResult` explícito.

Se algo falhar, não criar arquivo vazio com aparência de entrega válida. Se for necessário preservar diagnóstico, escrever log/relatório de falha separado do asset final.

### 6.4 Formato padrão por destino

| Destino | Formato inicial recomendado | Observação |
|---|---|---|
| Unreal Engine | FBX | Perfil de importação próprio; validar nomes e vínculos de colisão/LOD/socket |
| Unity | FBX como caminho nativo simples; GLB/glTF como opção com glTFast | Documentar o pacote Unity necessário para o caminho glTF |
| Godot | GLB padrão; glTF separado opcional | Validar no importador da versão suportada |
| Web | GLB padrão; glTF separado opcional | Extensões e compressão somente com runtime compatível |

A escolha final precisa ser confirmada com testes de assets representativos e com as versões reais de cada engine. A tabela é uma recomendação inicial de produto, não uma garantia de compatibilidade.

### 6.5 Manifesto e rastreabilidade

O manifesto deve se tornar um contrato verificável e útil fora do Blender. Recomenda-se incluir:

- `schema_version` sem ambiguidade;
- identificador estável do asset;
- nome original e nome exportado;
- Collection de origem e hierarquia relevante;
- tipo e finalidade de cada objeto;
- transform local e mundial, unidades e conversão aplicada;
- relação render mesh ↔ colisões ↔ LODs ↔ sockets;
- materiais, slots e texturas referenciadas;
- target, profile e opções efetivas de exportação;
- versão do Catalog Anchor e Blender;
- caminho relativo e hash/tamanho dos arquivos finais, quando viável;
- status da exportação e resultados da validação.

Não incluir caminhos absolutos de usuário por padrão se o manifesto puder ser distribuído; oferecer uma opção de diagnóstico local para informações sensíveis.

### 6.6 Batch export por Collection

Batch export é uma expansão de alto valor, mas precisa de semântica explícita:

- Collection de primeiro nível como unidade de exportação por padrão;
- regra documentada para Collections aninhadas;
- tratamento de objeto que pertence a várias Collections;
- política de objetos ligados/instanciados;
- exclusão de helpers não exportáveis;
- nomes de arquivo determinísticos e colisões de nomes;
- tratamento de dependências entre mesh, material, socket e colisão;
- execução parcial com relatório agregado, sem declarar o lote inteiro como sucesso se um item falhar.

### 6.7 Colisões, LOD e UV2

A evolução deve começar pela **validação e preservação de dados criados pelo artista**, não pela geração automática avançada.

- **Colisões:** validar tipo, prefixo, associação com mesh, transform, dimensões e geometria mínima; suportar convenções de cada destino. Decomposição automática de convex hull deve ficar fora do MVP.
- **LODs:** validar presença, cadeia de nomes, alinhamento, pivô e redução de geometria; geração automática por decimation deve ser opcional e posterior.
- **UV2/lightmap:** verificar existência, não sobreposição conforme perfil e nome/configuração esperada. Geração automática só deve entrar após testes em cenas variadas.
- **Atlas e bake:** adiar até haver requisito concreto, desenho de dependências de materiais/texturas e testes de qualidade. É funcionalidade de alto custo e risco.

### 6.8 Materiais e texturas

O manifesto deve descrever materiais e referências de textura, mas o add-on não deve prometer conversão perfeita de shaders arbitrários do Blender para materiais de engines. Definir um subconjunto PBR suportado, indicar propriedades não suportadas e relatar perdas de conversão. Evitar reescrever materiais da cena sem consentimento; oferecer preflight e cópia/duplicação de materiais quando houver transformação destrutiva.

### 6.9 Interface e experiência do usuário

Depois de estabilizar o modelo de exportação, a interface pode expor:

- alvo e preset;
- seleção, cena ou Collection;
- pasta de destino;
- formato;
- preflight/dry-run;
- política de sobrescrita;
- exportação individual ou em lote;
- progresso e cancelamento quando viável;
- resultados por asset e acesso ao relatório;
- ajuda contextual sobre regras específicas do destino.

O usuário deve conseguir executar a mesma operação por interface e por modo headless com o mesmo `ExportRequest`.

---

## 7. Arquitetura-alvo recomendada

### 7.1 Organização conceitual

A estrutura futura pode evoluir gradualmente para:

```text
catalog_anchor/
├── __init__.py
├── blender_manifest.toml
├── application/
│   ├── validation_service.py
│   ├── export_service.py
│   └── batch_service.py
├── core/
│   ├── models.py
│   ├── naming.py
│   ├── rules.py
│   ├── report.py
│   ├── manifest.py
│   ├── profiles.py
│   └── results.py
├── adapters/
│   └── blender/
│       ├── scene_collector.py
│       ├── context.py
│       ├── operators.py
│       └── registration.py
├── profiles/
│   ├── unreal.py
│   ├── unity.py
│   ├── godot.py
│   └── web.py
├── exporters/
│   ├── gltf.py
│   ├── fbx.py
│   └── manifest_writer.py
├── operators/
│   ├── validate_op.py
│   └── export_op.py
└── ui/
    ├── panel.py
    └── properties.py
```

Esta é uma organização de referência, não uma exigência de reestruturação imediata. Não criar pastas vazias nem mover arquivos por estética. Cada módulo novo deve corresponder a uma responsabilidade testável.

### 7.2 Princípios arquiteturais

1. **Núcleo puro:** `core/` não importa `bpy`, não acessa arquivos diretamente e não depende de engine.
2. **Adaptadores finos:** coleta e chamadas de operador ficam na camada Blender.
3. **Perfis declarativos:** regras e configurações de destino são dados explícitos, não condicionais duplicadas.
4. **Resultado verificável:** cada etapa devolve objeto de resultado; nenhuma chamada silenciosamente transforma falha em sucesso.
5. **Schema versionado:** mudanças no manifesto têm migração e testes.
6. **Idempotência:** repetir uma exportação com os mesmos inputs e configurações deve produzir resultados previsíveis.
7. **Operações seguras:** validar caminhos, sobrescrita e limpeza; nunca gravar fora do destino escolhido.
8. **Compatibilidade medida:** suporte significa versão testada em CI, não somente versão mínima escrita no TOML.
9. **Sem efeitos destrutivos por padrão:** não alterar malhas, materiais ou cena original durante exportação sem opção claramente identificada.
10. **Observabilidade:** relatórios claros, códigos de regra estáveis e logs com contexto suficiente para diagnosticar falhas.

### 7.3 Resultado padronizado de exportação

A operação deve retornar uma estrutura equivalente a:

```python
@dataclass
class ExportResult:
    success: bool
    status: str
    target: str
    profile: str
    output_files: list[str]
    manifest_path: str | None
    errors: list[Issue]
    warnings: list[Issue]
    validation_report: ValidationReport
```

A estrutura é ilustrativa; nomes finais, serialização e tipagem devem ser definidos durante a implementação. O ponto obrigatório é diferenciar sucesso real, falha, cancelamento, exportação parcial e resultado com avisos.

---

## 8. Plano mestre de evolução por fases

As fases abaixo são progressivas. Prioridades: **Crítica**, **Alta**, **Média** e **Baixa**. Complexidade: **Baixa**, **Média**, **Alta** ou **Muito alta**. As estimativas são relativas e servem para planejamento, não são promessas de prazo.

### Fase 0 — Correção dos contratos e preparação para desenvolvimento confiável

**Objetivo:** eliminar falsos positivos, ambiguidades e riscos antes de ampliar funcionalidades.

| ID | Tarefa e justificativa | Arquivos/módulos | Pré-requisitos | Prioridade / complexidade | Critério objetivo de conclusão e teste | Risco/observação |
|---|---|---|---|---|---|---|
| F0-01 | Definir suporte de Blender testável e atualizar a política de compatibilidade | `blender_manifest.toml`, `README.md`, `docs/TECNOLOGIAS.md`, `LIMITATIONS.md` | Decisão de produto sobre instalações suportadas | Crítica / Baixa | Matriz documentada; versões declaradas executadas em CI antes de serem anunciadas | 4.2 está EOL; não elevar mínimo sem testar |
| F0-02 | Unificar nomenclatura e identificar consumidores do módulo legado | `core/naming.py`, `naming.py`, `host-tests/test_naming.py`, docs | Inventário de importações | Crítica / Média | Uma fonte de verdade; testes provam que regras usadas pelo add-on são as mesmas documentadas | Não apagar API pública sem análise |
| F0-03 | Verificar e validar o retorno dos operadores Blender | `exporters/gltf_stub.py`, `exporters/fbx_stub.py` | Teste dentro do Blender | Crítica / Média | `CANCELLED` e exceções resultam em falha explícita; `FINISHED` + arquivo validado é necessário para sucesso | Retorno `FINISHED` sozinho não garante arquivo correto |
| F0-04 | Impedir fallback silencioso para assets vazios ou `.stub` no caminho de produção | Exporters e testes | Definir contrato de erro | Crítica / Média | Nenhum placeholder pode ser interpretado como export final; testes confirmam comportamento | Manter placeholders só em fixtures de teste |
| F0-05 | Sanitizar basename e confinar caminhos ao diretório de saída | `operators/export_op.py` e serviço de path | Definir política de nome | Crítica / Média | Casos `../`, caminho absoluto, separadores e nomes inválidos são rejeitados ou normalizados; teste comprova que não há escrita fora da pasta | Risco de sobrescrita/escape de diretório |
| F0-06 | Tratar seleção vazia, cancelamento, sobrescrita e falha parcial | `operators/export_op.py`, `core/report.py` | Contrato de `ExportResult` | Alta / Média | Cada condição retorna status claro e deixa relatório correto | Evitar resultados ambíguos |
| F0-07 | Corrigir a ordem de manifesto e exportação | `export_op.py`, `manifest_writer.py` | Contrato transacional | Alta / Média | Manifesto final só registra export validado; falhas não deixam manifesto de sucesso | Usar staging e publicação final |
| F0-08 | Escrita atômica do manifesto | `manifest_writer.py` | Definição de schema | Alta / Baixa | Interrupção durante escrita não corrompe manifesto anterior; testes de falha | `os.replace`/equivalente após arquivo temporário |
| F0-09 | Corrigir testes frágeis e instrumentação não usada | `host-tests/test_layout.py`, `conftest.py` | Nenhum | Alta / Baixa | Remover asserção tautológica; eliminar ou implementar helper; teste realmente falha em regressão | Evitar testes que passam sem verificar nada |
| F0-10 | Investigar origem e finalidade de `SPEC.md` e `vectors.bin` | `docs/SPEC.md`, `fixtures/vectors.bin`, documentação de projeto | Identificar autoria e contexto | Média / Baixa | Cada artefato tem finalidade, formato, origem e licença documentados ou decisão explícita de arquivamento | Não remover sem conhecer proveniência |
| F0-11 | Corrigir metadados públicos e documentação de licença | `blender_manifest.toml`, `docs/TECNOLOGIAS.md`, README | Decisão de canal de distribuição; titular dos direitos | Alta / Média | URL de exemplo removida; MIT corretamente indicada; documentação GPL-3 do portal descrita sem alterar LICENSE | Não relicenciar sem autorização |
| F0-12 | Adicionar primeira execução automatizada dentro do Blender | `tests/blender/`, CI workflow | Disponibilidade de Blender CLI | Crítica / Alta | Add-on importa/registra/desregistra e roda uma validação em Blender headless | Deve executar com Blender real, não mock |

**Gate para avançar:** nenhuma exportação deve ser apresentada como concluída sem verificação de status e de arquivo. Os contratos de erro e os testes mínimos em Blender precisam existir.

### Fase 1 — Núcleo de domínio, perfis e manifesto versionado

**Objetivo:** consolidar a base que sustenta múltiplos destinos sem duplicar regras.

| ID | Tarefa | Arquivos/módulos | Pré-requisitos | Prioridade / complexidade | Critérios de aceitação e testes |
|---|---|---|---|---|---|
| F1-01 | Definir DTOs completos para objeto, Collection, material, textura, socket, colisão e LOD | `core/models.py` ou `core/` atual | Fase 0 | Alta / Alta | Testes puros com fixtures; nenhum import de `bpy` no núcleo |
| F1-02 | Criar `TargetProfile` e presets versionados | `core/profiles.py`, `profiles/` | DTOs estáveis | Alta / Média | Perfil declara formatos, eixos, unidades, convenções e recursos suportados |
| F1-03 | Implementar regras com identificadores estáveis e severidade configurável | `core/rules.py`, `core/report.py` | Modelo de dados/perfis | Alta / Alta | Testes unitários por regra, sem dependência de Blender |
| F1-04 | Diferenciar transform local, mundial e transform final de exportação | `core/models.py`, `validators/scene.py` | Coleta expandida | Alta / Alta | Testes com hierarquias/parent transforms e conversões por perfil |
| F1-05 | Projetar schema de manifesto v2 e JSON Schema | `core/manifest.py`, `schemas/` | Campos de domínio definidos | Alta / Alta | JSON Schema validado; fixture v1 e estratégia de migração |
| F1-06 | Registrar perfil e opções efetivas no manifesto | Manifesto e serviço de exportação | F1-02/F1-05 | Média / Média | Manifesto permite reproduzir e auditar a exportação |
| F1-07 | Remover duplicação de convenções e criar testes de compatibilidade | `core/naming.py`, testes | F0-02 | Alta / Média | Matriz de nomes cobre casos válidos/inválidos e diferenças por destino |
| F1-08 | Definir IDs determinísticos e política para nomes duplicados | Core/manifesto | Modelo de asset | Média / Alta | Duas exportações iguais produzem IDs estáveis, sem colisão silenciosa |

**Gate para avançar:** núcleo e perfis testáveis sem Blender; manifesto documentado e validado por schema.

### Fase 2 — Exportadores reais e validação pós-exportação

**Objetivo:** transformar o protótipo em exportação verificável para formatos básicos.

| ID | Tarefa | Arquivos/módulos | Pré-requisitos | Prioridade / complexidade | Critérios de aceitação e testes |
|---|---|---|---|---|---|
| F2-01 | Criar adaptador Blender para glTF/GLB | `exporters/gltf.py`, `adapters/blender/` | Fase 1 e testes Blender | Crítica / Alta | Exporta cena de fixture no Blender e produz arquivo não vazio com status confirmado |
| F2-02 | Criar adaptador Blender para FBX | `exporters/fbx.py`, `adapters/blender/` | Fase 1 | Crítica / Alta | Exporta fixture real e confirma artefato; valida opções e eixos |
| F2-03 | Implementar `ExportResult` e fluxo transacional | `application/export_service.py`, `core/results.py` | F0-03 a F0-08 | Crítica / Alta | Sucesso/falha/cancelamento/parcial são diferenciados; nenhum manifesto inconsistente |
| F2-04 | Validar glTF/GLB com Khronos Validator na CI | CI, ferramentas de teste | F2-01 | Alta / Média | CI executa validator e falha para fixture inválida |
| F2-05 | Validar dependências e URIs de glTF separado | Exporter e pós-validador | F2-01 | Alta / Média | `.bin`/texturas referenciados existem e caminhos são relativos/seguros |
| F2-06 | Criar testes de round-trip/import no Blender | `tests/blender/` | F2-01/F2-02 | Alta / Alta | Exporta e reimporta fixtures com diferenças conhecidas e documentadas |
| F2-07 | Criar golden assets de teste com licença clara | `tests/assets/` | Seleção de fixtures | Média / Média | Cada asset inclui licença/origem; testes cobrem UV, materiais, objetos e transforms |
| F2-08 | Separar logs diagnósticos de arquivos entregáveis | Serviço/exporters | F2-03 | Média / Baixa | Falha gera relatório identificável, nunca asset falso |

**Gate para avançar:** glTF/GLB e FBX exportam arquivos reais em Blender headless; glTF passa validador; o fluxo relata falhas sem gerar falsos positivos.

### Fase 3 — Perfis de engine, Collections e contratos de assets

**Objetivo:** oferecer integração útil e diferenciada para cada destino, incluindo batch export.

| ID | Tarefa | Arquivos/módulos | Pré-requisitos | Prioridade / complexidade | Critérios de aceitação e testes |
|---|---|---|---|---|---|
| F3-01 | Perfil Unreal: naming, FBX, unidades/eixos, colisões e LOD | `profiles/unreal.py` | F2 | Alta / Alta | Fixtures com mesh/colisões/LOD importadas em versão Unreal declarada; convenções validadas |
| F3-02 | Perfil Unreal: sockets e relação por asset | `profiles/unreal.py`, manifesto | F3-01 | Alta / Alta | Socket vinculado ao mesh correto; teste de importação com asset isolado |
| F3-03 | Perfil Unity: FBX nativo e glTF/glTFast opcional | `profiles/unity.py`, docs | F2 | Alta / Média | Projeto de exemplo importa cada caminho com dependências documentadas |
| F3-04 | Perfil Godot: GLB padrão e glTF separado | `profiles/godot.py` | F2 | Alta / Média | Projeto de teste Godot importa os formatos e verifica recursos essenciais |
| F3-05 | Perfil Web: GLB/glTF e matriz de extensões | `profiles/web.py` | F2 | Média / Média | GLB abre em runtime Web de referência; extensões obrigatórias explicitadas |
| F3-06 | Export por Collection com semântica definida | `application/batch_service.py`, collector, UI | F2 | Alta / Alta | Collections aninhadas, múltiplos membros, helpers e dependências cobertos por testes |
| F3-07 | Nomes determinísticos e detecção de colisão de arquivos no lote | Serviço batch | F3-06 | Alta / Média | Nenhum asset sobrescreve outro sem política explícita |
| F3-08 | Relatório consolidado de lote | `core/report.py`, UI | F3-06 | Média / Média | Relatório distingue sucesso, erro e item ignorado por asset |
| F3-09 | Validar colisões específicas de cada destino | `core/rules.py`, perfis | F3-01 | Alta / Alta | Associação e convenções verificadas em fixtures representativas |
| F3-10 | Validar cadeia de LOD sem geração automática | `core/rules.py`, perfis | F3-01 | Média / Média | LODs nomeados, alinhados e associados; erros reproduzíveis |

**Gate para avançar:** pelo menos um fluxo real por engine priorizada, com dependências, limitações e versão alvo explícitas. Não declarar suporte genérico sem teste no importador real.

### Fase 4 — Preparação avançada de ativos

**Objetivo:** ampliar preparação de assets apenas quando houver necessidade e testes que sustentem cada operação.

| ID | Tarefa | Arquivos/módulos | Pré-requisitos | Prioridade / complexidade | Critérios de aceitação e testes |
|---|---|---|---|---|---|
| F4-01 | Validação aprofundada de UVs e UV2/lightmap | Regras/perfis | Fase 3 | Média / Alta | Verifica canais, nomes e requisitos por destino; fixtures sobrepostas/não sobrepostas |
| F4-02 | Geração opcional de UV2 | Adaptador Blender | F4-01 | Baixa / Muito alta | Operação opt-in, não destrutiva por padrão, com comparação visual e testes |
| F4-03 | Validação de materiais PBR e texturas | Core/perfis/manifesto | F1 e F3 | Média / Alta | Identifica propriedades suportadas, ausentes e não conversíveis |
| F4-04 | Validação geométrica de colisões | Core/adaptador Blender | F3-09 | Média / Alta | Regras de geometria e limites documentados, sem geração automática inicialmente |
| F4-05 | Validação de densidade/contagem de polígonos por LOD | Core/perfis | F3-10 | Média / Média | Limiares configuráveis por perfil; relatório reproduzível |
| F4-06 | Bake/atlas de texturas | Módulo opcional próprio | F4-03 | Baixa / Muito alta | Só iniciar após requisito de produto; testes de qualidade e reversibilidade |
| F4-07 | Geração de colisão convexa automática | Módulo opcional | F4-04 | Baixa / Muito alta | Comparação geométrica, limites e intervenção manual claramente documentados |

**Regra de escopo:** UV2 automática, atlas, bake e decomposição convexa não devem atrasar os exportadores confiáveis nem ser tratados como requisitos do primeiro release de produção.

### Fase 5 — Experiência, distribuição e manutenção

**Objetivo:** tornar o add-on instalável, documentado, testável e sustentável.

| ID | Tarefa | Arquivos/módulos | Pré-requisitos | Prioridade / complexidade | Critérios de aceitação e testes |
|---|---|---|---|---|---|
| F5-01 | Interface com perfis, diretório, formato e Collection | `ui/`, operadores | Fase 2/3 | Alta / Média | UI usa os mesmos serviços e contratos do modo headless |
| F5-02 | Dry-run/preflight e política de sobrescrita | UI/application | F2/F3 | Alta / Média | Preview mostra arquivos e erros antes de exportar |
| F5-03 | Progresso, cancelamento e relatório de lote | UI/application | F3-08 | Média / Alta | Cancelamento não deixa arquivos finais parciais ou manifesto incorreto |
| F5-04 | CLI/headless estável para automação | Application/adaptadores | F2 | Média / Alta | Operações reproduzíveis em Blender background com saída estruturada |
| F5-05 | Build e validação oficiais de extensão | CI, tools, manifesto | F0-11 | Alta / Média | `blender --command extension validate` e `build` executados na matriz |
| F5-06 | CI para matriz Blender/Python e qualidade | `.github/workflows/`, `pyproject.toml` | F0-12 | Crítica / Média | Host tests + Blender headless + lint + schema + packaging |
| F5-07 | Documentação de usuário e compatibilidade por engine | `README.md`, `docs/` | Perfis estáveis | Alta / Média | Instalação, presets, limitações e versões testadas claros |
| F5-08 | Política de releases e versionamento do schema | `CHANGELOG.md`, docs, tags | F1/F2 | Média / Média | Releases reproduzíveis, notas de mudança e migração do manifesto |
| F5-09 | Escolha e validação do canal de distribuição | `LICENSE`, manifesto, release docs | Decisão dos titulares | Alta / Média | Licença e canal coerentes; sem alteração unilateral da MIT |

---

## 9. Mapeamento de arquivos: estado atual → evolução

| Área atual | Ação recomendada | Destino provável |
|---|---|---|
| `core/naming.py` | Preservar como fonte única e ampliar por perfil | `core/naming.py` + regras de perfil |
| `catalog_anchor/naming.py` | Auditar dependências e consolidar | Migrar testes/consumidores para núcleo; remover apenas após confirmação |
| `core/rules.py` | Dividir regras por domínio quando crescer; adicionar IDs/contexts | `core/rules.py` ou `core/rules/` |
| `core/report.py` | Preservar e enriquecer | `core/report.py` |
| `core/manifest.py` | Evoluir schema e relações | `core/manifest.py`, `schemas/manifest-v2.schema.json` |
| `validators/scene.py` | Reposicionar como coletor Blender fino | `adapters/blender/scene_collector.py` |
| `exporters/gltf_stub.py` | Substituir por exportador real com verificação | `exporters/gltf.py` + adapter Blender |
| `exporters/fbx_stub.py` | Substituir por exportador real com perfil | `exporters/fbx.py` + perfil Unreal/Unity |
| `exporters/manifest_writer.py` | Escrita atômica e validação | Preservar nome ou mover para infraestrutura |
| `operators/export_op.py` | Tornar adaptador de UI para serviço | `application/export_service.py` + operador fino |
| `operators/validate_op.py` | Continuar como adaptador Blender | Preservar e testar no Blender |
| `ui/panel.py` | Acrescentar propriedades e feedback após contratos | `ui/panel.py`, `ui/properties.py` |
| `sides.py` | Verificar uso externo e necessidade; criar testes ou arquivar | Manter somente com responsabilidade explícita |
| `host-tests/` | Corrigir lacunas e manter testes puros | `tests/host/` (opcional) |
| inexistente | Adicionar testes reais em Blender | `tests/blender/` |
| inexistente | Adicionar workflow CI | `.github/workflows/` |
| `tools/pack_extension.py` | Manter como helper, mas validar com CLI oficial | `tools/` + CI oficial |
| `tools/dev.py` | Diferenciar build Python de extensão Blender | Documentar e simplificar comandos |
| `docs/SPEC.md`, `fixtures/vectors.bin` | Descobrir proveniência e documentar | Manter, converter ou retirar conforme evidência |
| `blender_manifest.toml` | Corrigir website, mínimo e metadados após decisão de suporte | `catalog_anchor/blender_manifest.toml` |

---

## 10. Plano de testes e critérios de qualidade

### 10.1 Pirâmide de testes

**A. Testes puros de host**

Continuar cobrindo:

- nomenclatura e classificação;
- regras e seus limites;
- transforms e conversões;
- perfis;
- serialização e schema do manifesto;
- determinismo de IDs e nomes;
- caminhos e segurança;
- merge de relatórios;
- resultados de exportação simulados.

Os testes de host devem ser rápidos e independentes de Blender. Mocks são apropriados aqui, mas não substituem os testes integrados.

**B. Testes dentro do Blender**

Executar Blender em modo background com scripts de teste. A suíte deve:

1. iniciar Blender com cena factory/startup limpa;
2. importar o pacote e executar `register()`;
3. executar `unregister()` sem deixar classes registradas;
4. criar ou abrir cenas de fixture;
5. coletar fatos da cena por meio da API real;
6. executar validação e comparar os resultados;
7. exportar FBX e GLB/glTF reais;
8. confirmar retorno dos operadores, arquivos e conteúdo;
9. reimportar quando a API permitir e comparar propriedades essenciais;
10. finalizar com exit code não zero em falha.

Comando conceitual:

```bash
blender --background --factory-startup --python tests/blender/run_suite.py
```

O script e o comando definitivos devem ser adaptados às versões suportadas e ao modo de empacotamento do add-on.

**C. Validação independente de formato**

- executar Khronos glTF Validator em `.gltf` e `.glb`;
- verificar buffers, imagens, URIs e arquivos auxiliares;
- testar nomes e ausência de caminhos absolutos indevidos;
- verificar arquivo não vazio e estrutura válida;
- gerar relatórios de validação arquiváveis na CI.

**D. Testes de importação nas engines**

Criar projetos de referência mínimos:

- Unreal: importar FBX de mesh simples, mesh com colisão, LOD e socket;
- Unity: importar FBX e, separadamente, glTF/GLB com pacote glTFast;
- Godot: importar GLB e glTF;
- Web: carregar GLB/glTF no runtime de referência com as extensões que o perfil promete.

As importações podem exigir máquinas/agentes especializados e não precisam ocorrer em toda execução de CI. Entretanto, cada release que anuncie suporte a uma engine deve ter evidência de uma rodada de integração nessa engine.

### 10.2 Matriz proposta

| Ambiente | Uso | Política |
|---|---|---|
| Blender 4.5 LTS | Compatibilidade LTS | Execução integral de host+Blender tests |
| Blender 5.2 LTS | Compatibilidade LTS atual | Execução integral de host+Blender tests |
| Blender 5.3 estável | Compatibilidade com versão estável | Smoke tests e, progressivamente, suíte integral |
| Unreal Engine | Integração FBX | Testes de importação por versão alvo declarada |
| Unity + glTFast | Integração glTF opcional | Projeto fixture com versão de pacote fixada |
| Godot | Importação GLB/glTF | Projeto fixture e validação dos recursos esperados |
| Runtime Web/Three.js | Interoperabilidade Web | Testes de carregamento com configuração explícita |

### 10.3 Ferramentas de desenvolvimento

Recomendações opcionais, não dependências do usuário final:

- `pytest` para testes de host;
- `Ruff` para lint e formatação, com regras ajustadas ao projeto;
- `coverage` para observar cobertura do núcleo;
- type checking gradual (por exemplo, `mypy` ou ferramenta equivalente) em DTOs e serviços;
- JSON Schema para validar manifestos;
- Khronos glTF Validator para glTF/GLB;
- CLI oficial Blender para validar/buildar a extensão.

A adoção de ferramentas deve melhorar diagnóstico sem aumentar desnecessariamente o runtime do add-on.

### 10.4 Critérios mínimos para considerar uma versão de produção

Uma versão não deve ser chamada de pronta para produção antes de cumprir todos os pontos aplicáveis:

- instalação, registro e desregistro testados no Blender suportado;
- testes de host e Blender passando;
- export real de cada formato anunciado;
- saída validada por formato e sem placeholders;
- manifesto correspondente aos arquivos efetivamente exportados;
- caminhos e sobrescritas seguros;
- perfis com limitações documentadas;
- pelo menos um teste de importação na engine para cada integração anunciada;
- empacotamento/validação oficial do Blender quando aplicável ao canal de distribuição;
- licença, metadados e documentação coerentes.

---

## 11. Riscos, dependências e decisões técnicas

| Risco/decisão | Impacto | Mitigação | Prioridade |
|---|---|---|---|
| Exportador reportar sucesso sem produzir asset real | Muito alto | Verificar status, arquivo, formato e validação independente | Crítica |
| Fallback vazio ser confundido com export válido | Muito alto | Proibir fallback no caminho de produção; placeholder somente em teste | Crítica |
| Caminho de saída escapar da pasta definida | Alto | Sanitização e resolução/confinamento de caminho | Crítica |
| Duas convenções de naming divergentes | Alto | Uma fonte de verdade e suíte de regressão | Crítica |
| `EMPTY` genérico ser tratado como socket | Alto | Prefixo/atribuição explícita e relação com mesh | Alta |
| Manifesto ser gravado antes da exportação | Alto | Transação, staging e status final | Alta |
| Compatibilidade Blender 4.2 declarada após EOL | Médio/alto | Definir matriz baseada em testes e atualizar documentação | Alta |
| MIT incompatível com política do portal oficial | Alto para publicação no portal | Preservar MIT e escolher distribuição externa, ou consultar titulares para opção de licenciamento autorizada | Alta |
| Unity glTF pressupor importador disponível | Médio/alto | Explicitar glTFast e oferecer FBX | Alta |
| Regras de Unreal insuficientes para colisões/sockets | Alto | Perfil específico e fixture de importação | Alta |
| Testes apenas em Python host | Alto | Suíte Blender headless e testes de engines | Crítica |
| Assets de exemplo com licença incerta | Médio | Registrar licença individual e usar assets próprios/CC0 | Média |
| Dependências externas excessivas no Blender | Médio | Runtime mínimo; ferramentas extras apenas em dev/CI | Média |
| Geração automática de UV/bake/colisão cedo demais | Alto custo e risco | Adiar; começar por validação e preservar autoria | Média |
| Schema de manifesto quebrar consumidores | Alto | Versionar, documentar e manter migrações | Alta |
| Mudanças em API do Blender entre versões | Médio/alto | Matriz de versões, adaptadores e testes de regressão | Alta |

### 11.1 Decisões que precisam de confirmação do responsável pelo projeto

Estas decisões não podem ser resolvidas apenas por código:

1. **Público-alvo:** pipeline pessoal/estúdio pequeno ou add-on público genérico?
2. **Engines prioritárias:** todas têm o mesmo peso ou Unreal/Godot/Unity/Web devem ser escalonadas?
3. **Versão mínima do Blender:** aceitar apenas versões com suporte ativo ou manter compatibilidade legada quando tecnicamente possível?
4. **Distribuição:** manter MIT e publicar fora do portal oficial, ou estudar uma licença adicional autorizada pelos titulares?
5. **Formato Unity:** FBX como padrão ou glTF com dependência glTFast?
6. **Granularidade de batch:** Collection de primeiro nível, Collection selecionada ou uma política configurável?
7. **Escopo de preparação:** o produto deve validar assets criados pelo artista ou também modificá-los automaticamente?

O plano recomenda começar com o escopo mais confiável: validação, exportação real, manifesto, batch por Collection e perfis claros. Recursos destrutivos/automáticos ficam para depois.

---

## 12. Referências, links e fontes utilizadas

As fontes abaixo foram consultadas em 7 de dezembro de 2026. A data de consulta não significa que todas as páginas tenham sido atualizadas nessa data; versões, releases e datas específicas devem ser conferidas novamente antes de cada release do Catalog Anchor.

### Documentação oficial Blender

1. Blender 4.2 LTS: https://www.blender.org/download/lts/4-2/
2. Blender 4.5: https://www.blender.org/releases/4-5/
3. Blender 5.2 LTS: https://www.blender.org/releases/5-2/
4. Blender 5.3: https://www.blender.org/releases/5-3/
5. Extensões — Getting Started: https://docs.blender.org/manual/en/5.2/advanced/extensions/getting_started.html
6. Extensões — Licenses: https://docs.blender.org/manual/en/5.2/advanced/extensions/licenses.html
7. Extensões — CLI: https://docs.blender.org/manual/en/5.2/advanced/command_line/extension_arguments.html
8. Template do manifesto: https://github.com/blender/blender/blob/main/scripts/templates_toml/blender_manifest.toml
9. Operator Gotchas: https://docs.blender.org/api/main/info_gotchas_operators.html
10. `bpy.ops`: https://docs.blender.org/api/current/bpy.ops.html
11. Exportadores Blender: https://docs.blender.org/api/current/bpy.ops.export_scene.html
12. Python e argumentos de linha de comando: https://docs.blender.org/manual/en/5.2/advanced/command_line/arguments.html

### Engines e formatos

13. Unreal Engine — FBX Static Mesh Pipeline: https://dev.epicgames.com/documentation/unreal-engine/fbx-static-mesh-pipeline-in-unreal-engine
14. Epic Games Blender Tools: https://github.com/EpicGames/BlenderTools
15. Epic Games Blender Tools releases: https://github.com/EpicGames/BlenderTools/releases
16. Unity Technologies — glTFast: https://github.com/Unity-Technologies/com.unity.cloud.gltfast
17. Godot — Importing 3D scenes: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/index.html
18. Godot — Available 3D formats: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/available_formats.html
19. Three.js — GLTFLoader: https://threejs.org/docs/pages/GLTFLoader.html
20. Khronos — glTF 2.0 Specification: https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html
21. Khronos — glTF Validator: https://github.com/KhronosGroup/glTF-Validator
22. Khronos — glTF Sample Assets: https://github.com/KhronosGroup/glTF-Sample-Assets
23. Khronos — glTF Blender I/O: https://github.com/KhronosGroup/glTF-Blender-IO

### Projetos de referência e testes

24. Blender Asset Exporter: https://github.com/stom66/blender-asset-exporter
25. Batch Unity Export: https://github.com/ulasozguler/batch-unity-export
26. Blender Studio Asset Pipeline: https://studio.blender.org/tools/addons/asset_pipeline
27. Blender add-on testing template: https://github.com/semagnum/addon_testing

### Cuidados ao utilizar fontes de terceiros

- Verificar novamente a licença no próprio repositório e no arquivo `LICENSE` da versão/tag que venha a ser estudada.
- Não copiar código GPL para o projeto MIT sem análise de compatibilidade e autorização/licenciamento adequado.
- Não supor que popularidade, número de estrelas ou presença no GitHub indiquem manutenção ou compatibilidade atual.
- Para amostras glTF, verificar a licença de cada asset individual, não apenas a licença do repositório agregador.
- Tratar documentação da engine como contrato de referência; testes reais continuam obrigatórios.

---

## 13. Conclusão e ordem de execução recomendada

O Catalog Anchor tem uma finalidade clara e uma base arquitetural promissora, mas ainda não reúne evidências suficientes para ser tratado como pipeline de produção. O núcleo puro e a separação entre regras e `bpy` merecem ser preservados. O investimento inicial deve se concentrar em confiabilidade, contratos e testes reais — não em adicionar muitas funcionalidades avançadas imediatamente.

### Ordem recomendada

1. **Corrigir os bloqueadores da Fase 0:** nomenclatura única, caminhos seguros, retorno dos operadores, ausência de fallback enganoso, manifesto consistente e documentação/compatibilidade corretas.
2. **Criar testes reais dentro do Blender e CI:** sem essa fundação, novas funcionalidades continuarão difíceis de verificar.
3. **Estabilizar domínio, perfis e schema do manifesto:** definir com precisão o que é mesh, colisão, LOD, socket, material e asset exportável.
4. **Entregar exportação FBX e GLB/glTF real:** verificar arquivos e validar o resultado, sem declarar sucesso por ausência de exceção.
5. **Adicionar perfis por engine e batch por Collection:** primeiro os casos fundamentais e verificáveis, depois os recursos específicos.
6. **Validar importação nas engines prioritárias:** documentar versões, dependências e limitações.
7. **Somente então ampliar para UV2, bake, atlas e geração automática de colisões/LODs.**
8. **Finalizar experiência, empacotamento e releases:** usar validação oficial do Blender e uma política de distribuição compatível com a licença mantida pelo projeto.

### Critério de sucesso do plano

O objetivo não é tornar o projeto maior em número de arquivos ou funcionalidades. É fazer com que cada etapa produza resultados corretos, previsíveis, reproduzíveis e verificáveis. O Catalog Anchor estará pronto para ser considerado um pipeline confiável quando conseguir coletar dados reais de uma cena, validar os contratos do perfil escolhido, exportar arquivos reais, validar esses arquivos, produzir um manifesto fiel e demonstrar importação correta nos destinos que declara suportar.

**Status desta entrega:** auditoria, pesquisa e planejamento concluídos dentro dos limites descritos. Nenhuma funcionalidade foi implementada e nenhum arquivo original do projeto foi alterado.
