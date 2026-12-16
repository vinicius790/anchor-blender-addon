# Convenções de assets e validação

## Prefixos canônicos

| Prefixo | Tipo | Uso |
|---|---|---|
| `SM_` | Static mesh | Mesh estático renderizável |
| `SK_` | Skeletal mesh | Mesh deformável |
| `SKEL_` | Skeleton/armature | Armature/estrutura esquelética |
| `M_` | Material | Material atribuído ao mesh |
| `UCX_` | Colisão convexa | Mesh auxiliar de colisão associado ao mesh-base |
| `UBX_` | Colisão box | Volume/mesh auxiliar do tipo box |
| `USP_` | Colisão esfera | Volume/mesh auxiliar do tipo esfera |
| `UCP_` | Colisão cápsula | Volume/mesh auxiliar do tipo cápsula |
| `SOCKET_` | Socket | Empty auxiliar ligado ao mesh ou armature |

Nomes usam ASCII, começam com letra e contêm letras, números ou underscores. Espaços, acentos, pontuação e separadores de caminho não são permitidos. O basename de arquivo tem regras próprias de sanitização.

## LOD

Use sufixo `_LOD<n>` para variantes de nível de detalhe, por exemplo `SM_Crate_LOD1`. O nome-base antes do sufixo precisa corresponder a um mesh renderizável existente (`SM_Crate`). O índice é numérico e não negativo. O Catalog Anchor valida a relação nominal, a monotonicidade da contagem de triângulos e, com orçamento configurado, a razão entre níveis (`max_lod_ratio`), o alinhamento de pivô e as dimensões (`LOD_*`); não gera LODs nem avalia a qualidade visual da redução poligonal.

## Colisões

A colisão deve identificar o mesh-base após o prefixo, por exemplo `UCX_SM_Crate` ou `UBX_SM_Crate_01` associado a `SM_Crate`. O código remove um sufixo numérico opcional ao comparar o identificador-base. Com o grupo `collision` ativo e o coletor da UI/CLI, malhas `UCX_` com até 2 000 vértices têm a convexidade verificada (`COLLISION_NOT_CONVEX`, erro; `COLLISION_CONVEXITY_UNKNOWN`, info, quando não foi analisada). A engine continua sendo a autoridade sobre a interpretação final do collider e da geometria. Malhas de colisão não exigem UV renderizável.

## Sockets

Socket é um `EMPTY` nomeado `SOCKET_...`. Deve ser filho do mesh ou armature correspondente, e o objeto-pai deve estar no escopo da exportação. O manifesto registra transform local e nome do pai. Transform mundial é coletado para diagnóstico no snapshot, mas não substitui o cálculo de convenção da engine.

## Transforms e unidades

- Escala local do mesh/armature deve ser (1,1,1), dentro da tolerância definida no código.
- Rotação local diferente de zero gera aviso, não erro automático: pivôs, rigging e alguns fluxos podem exigir transforms intencionais.
- O coletor registra localização, rotação e escala locais e mundiais.
- `unit_scale` precisa ser finito e positivo. No sistema métrico, valor diferente de 1 gera aviso para confirmar conversão.
- Eixos são avaliados contra o perfil de destino. Diferença de eixos é informativa; a transformação efetiva depende do operador de exportação.

## UVs e materiais

Todo mesh renderizável precisa de pelo menos um UV layer. Quando alguma regra ativa precisa (limite de UV no orçamento efetivo, como no preset `mobile`, ou `uv_distortion_check`), o coletor calcula texel density, overlap, área fora de [0,1] e distorção por UV layer (`UV_*`); malhas com mais de 50 000 faces ficam sem métricas e sem issue. UV layers cujo nome indica lightmap têm regras próprias (`UV_LIGHTMAP_OVERLAP`). O add-on não cria UV2 nem corrige UVs. Materiais atribuídos devem usar prefixo `M_`. O snapshot coleta propriedades básicas e alguns valores do nó Principled BSDF quando disponíveis; o relatório de materiais do manifesto separa valores `constant` de canais `not_evaluated` (socket ligado a outro nó) e não garante conversão visual idêntica na engine. Node groups e nós procedurais não são exportados pelo glTF (`NODE_GROUP_NOT_EXPORTABLE`, `MATERIAL_NODE_NOT_EXPORTABLE`).

Texturas de imagem são registradas no manifesto com path hint (nome do arquivo), estado packed, existência observada e materiais usuários. O add-on não copia nem empacota texturas externas. Confira as dependências do asset antes de mover o pacote para outro computador.

## Collections e exportação em lote

Collections de primeiro nível da cena são unidades do batch. Objetos de subcollections são incluídos recursivamente. Collection sem mesh/armature não gera export. Objetos que pertencem a mais de uma Collection podem ser repetidos nos lotes, pois essa relação é mantida em vez de deduplicada silenciosamente. Os nomes de Collection são convertidos em basenames seguros; separadores e caracteres inválidos são normalizados. Se duas Collections resultarem no mesmo basename, o sistema acrescenta um sufixo determinístico para evitar colisão de arquivos.

## Presets de nomes por engine

`rules.naming_preset` (em `catalog_anchor.toml` ou override) ativa, no grupo `naming`, a verificação da convenção da engine além da convenção nativa descrita acima; sem ele nada muda.

- `unreal`: `SM_`/`SK_` para malhas, colisões `UCX_`/`UBX_`/`USP_`/`UCP_<malha>`, `SOCKET_<nome>`, LODs `<malha>_LOD<n>` (LOD0 obrigatório, até 8 níveis) e materiais `M_`/`MI_`.
- `unity`: LODs `<malha>_LOD<n>` e colisões `<nome>_collider`.
- `godot`: sufixos de importação de cena (`-col`, `-convcolonly`, `-noimp`, `-rigid`, `-navmesh`, ...).

Códigos `NAMING_*` (por exemplo `NAMING_PREFIX_MISSING`, `NAMING_INVALID_CHARS`). Severidade `error` só quando a engine interpretaria o nome de forma incorreta; desvios de convenção são `warning`; estilo é `info`. As convenções seguem a documentação pública das engines e podem divergir de convenções de estúdio.

## Relatórios

Códigos de issue são identificadores estáveis que podem ser usados em automação:

- `NAME_*`, `NAMING_*`: identificação e convenção de nomes (nativa e presets de engine; `NAME_DATA_MISMATCH` sugere o nome esperado, sem renomear);
- `SCALE_*`, `ROTATION_*`, `UNIT_*`: transforms e unidades;
- `UV_*`, `MESH_*`, `TOPOLOGY_*`: geometria, UV e topologia;
- `COLLISION_*`, `LOD_*`, `SOCKET_*`: relações entre assets;
- `BUDGET_*`, `CAD_*`: orçamentos técnicos e assets vindos de CAD;
- `MODIFIER*`, `SHAPE_KEY*`: modifiers (visibilidade, duplicatas vinculadas) e shape keys;
- `COLLECTION_*`, `CUSTOM_PROP*`, `NODE_GROUP_*`, `MATERIAL_*`: Collections, propriedades customizadas e materiais;
- `FORMAT_OUTSIDE_PROFILE`, `RULE_MODULE_*`: formato fora do perfil e falha de módulo de regras;
- `EXPORT_*`: solicitação, execução e publicação de saída.

Severidades: `error` bloqueia por padrão; `warning` informa risco a revisar; `info` comunica condição ou diferença não bloqueante. A opção de exportar com erros deve ser usada apenas conscientemente e o manifesto ainda não é prova de conformidade com a engine.
