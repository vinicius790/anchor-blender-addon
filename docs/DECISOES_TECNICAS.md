# Decisões técnicas registradas

## ADR-001 — Núcleo independente de `bpy`

**Decisão:** regras, modelos, perfis, caminhos, migrações e manifests ficam em Python padrão.

**Motivo:** permite testes host rápidos e reduz acoplamento à API Blender. O adaptador coleta snapshots e não expõe referências vivas ao domínio.

## ADR-002 — Validar sem corrigir a cena automaticamente

**Decisão:** o preflight gera issues, não aplica transforms, altera UVs ou modifica meshes.

**Motivo:** correções automáticas podem destruir decisões artísticas ou de rigging. A correção deve ser explícita e revisável.

## ADR-003 — Exportadores Blender oficiais

**Decisão:** FBX e glTF/GLB usam operadores mantidos pelo Blender, com verificação pós-export.

**Motivo:** evitar implementar parsers/escritores de formatos complexos no add-on. A ausência de operador é erro explícito. A API exata deve ser validada por versão.

## ADR-004 — Manifesto sidecar versionado

**Decisão:** cada export pode produzir JSON v3 com schema, provenance e hashes; migrações são explícitas.

**Motivo:** facilitar auditoria e automação sem depender de introspecção da engine. Dados ausentes continuam desconhecidos.

## ADR-005 — glTF preflight não equivale ao validator oficial

**Decisão:** o add-on faz verificações locais críticas e delega conformidade integral ao Khronos Validator.

**Motivo:** evitar alegação falsa de implementação integral da especificação e reduzir manutenção de regras normativas duplicadas.

## ADR-006 — Sobrescrita opt-in e publicação por staging

**Decisão:** saída é gerada em pasta temporária, verificada e publicada com política de backup/rollback; sobrescrita é desativada por padrão.

**Motivo:** minimizar perda de dados por falhas previsíveis. Não se promete atomicidade durável contra falhas físicas.

## ADR-007 — Preservação da licença e dos artefatos legados

**Decisão:** licença MIT e arquivos cuja origem/semântica não foi comprovada são preservados.

**Motivo:** uma refatoração técnica não concede direito de relicenciar ou descartar dados desconhecidos.


## ADR-008 — Benchmark de host antes de otimização

**Decisão:** medir separadamente validação do core e construção do manifesto com workload sintético, aquecimento e múltiplas amostras.

**Motivo:** profiling e medição empírica ajudam a localizar hotspots e impedir que otimizações sejam baseadas em suposição. O benchmark não representa renderização, operação Blender, desempenho de engine ou consumo energético.

## ADR-009 — Biblioteca científica com proveniência explícita

**Decisão:** preservar a fonte original, deduplicar pares título/URL, manter as ocorrências originais e não completar campos bibliográficos sem verificação.

**Motivo:** o acervo fornecido contém duplicatas, PDFs com nomes incompatíveis com seu conteúdo e metadados genéricos. Uma biblioteca menor, auditável e honesta é mais útil do que inflar o projeto com 1.000 fichas-template como se fossem 1.000 estudos independentes.

## ADR-010 — Configuração por projeto e presets declarativos

**Decisão:** orçamentos e grupos de regras vêm de camadas declarativas (perfil < preset JSON < `catalog_anchor.toml` < UI/CLI), validadas por schema; presets são carregados só pelo nome entre os embutidos.

**Motivo:** reprodutibilidade em CI e revisão por pull request. Limites de preset são pontos de partida e não requisitos de engine; opções declaradas na configuração precisam ter consumidor (teste `host-tests/test_audit_wiring.py`).

## ADR-011 — Análises caras de coleta ligam só quando uma regra as consome

**Decisão:** métricas de UV, convexidade de colisão e topologia profunda são opt-in no coletor; `collect_options_for_rules()` as liga a partir das regras ativas e do orçamento efetivo. Malhas acima dos limites ficam com métricas `null` e sem issue.

**Motivo:** o custo cresce com a densidade das malhas e `None` significa "não calculado", nunca "aprovado".

## ADR-012 — Registro de exportadores e ferramentas externas opcionais

**Decisão:** FBX, glTF, OBJ, USD e `gltfpack` compartilham a assinatura do exportador e são validados estruturalmente; ferramentas externas (`gltfpack`, Khronos Validator) são detectadas, nunca embutidas nem baixadas, e a ausência vira `not_available`/aviso, jamais sucesso.

**Motivo:** manter o add-on sem binários opacos (`check_release`) e a verificação honesta.

## ADR-013 — Manifesto 3.1 e migrações em memória

**Decisão:** o manifesto gravado é o v3.1 (`schema_version` 3); v1, v2 e v3 são migrados em memória e nenhum campo ausente é inventado (`khronos_validated` e `engine_import_verified` nascem `null`).

**Motivo:** compatibilidade com consumidores antigos sem relaxar a rastreabilidade.

## ADR-014 — Integrações opt-in e sem segredos

**Decisão:** Kitsu, webhook e MCP não rodam no `core/`; rede só com opção explícita, dry-run por padrão, permissão `network` declarada, segredos somente em variáveis de ambiente e removidos de payloads/manifestos; o MCP usa stdio e ferramentas tipadas, sem execução arbitrária.

**Motivo:** privacidade e superfície de ataque mínima.

## ADR-015 — Releases reprodutíveis e verificadas contra o código

**Decisão:** `release/` é regenerado offline por `pack_extension`, `build_wheel` e `check_release --write-checksums`; o gate compara o conteúdo dos artefatos com `catalog_anchor/` e reprova defasagem. Nenhuma publicação, assinatura ou submissão é feita automaticamente (itens P5-2/P5-3 e a licença, P8-2, aguardam o titular).

**Motivo:** impedir distribuir código que não é o do repositório.
