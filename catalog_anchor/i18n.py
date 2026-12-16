"""Internacionalização pt_BR/en_US do Catalog Anchor (P4-6).

Propósito
    Catálogo único de mensagens da interface (``operators/`` e ``ui/``) e das mensagens
    previstas (preparação assistida, visualizador de relatório, asset browser, snapshot,
    cópias temporárias, exportação OBJ/USD, perfis ``mobile``/``web_product``), mais as
    funções que o consomem:

    * :func:`build_translations_dict` e :func:`register`/:func:`unregister` integram o
      catálogo ao sistema de tradução do Blender (``bpy.app.translations``). Todo texto
      passado a ``text=``, ``name=``, ``description=``, ``bl_label`` e ``bl_description``
      cujo valor seja um ``msgid`` do catálogo é traduzido pelo próprio Blender, sem
      alterar o código dos operadores.
    * :func:`translate` e :func:`tr` traduzem mensagens montadas em tempo de execução
      (``self.report``, textos com campos ``{campo}``).
    * :func:`missing_translations`, :func:`placeholder_mismatches`, :func:`find_missing_keys`
      e :func:`extract_ui_strings` são funções **puras** (sem ``bpy``) que detectam chaves
      faltantes; :func:`check_sources` e a CLI as aplicam ao código-fonte.

Convenção de chaves
    O ``msgid`` é o texto-fonte exatamente como aparece no código: rótulos novos são
    escritos em inglês (convenção do Blender) e os textos legados em português permanecem
    como estão. Cada entrada tem **ambas** as traduções (``pt_BR`` e ``en_US``); no idioma
    do texto-fonte a tradução é idêntica ao ``msgid``. Campos dinâmicos usam ``{campo}``
    e devem existir nos dois idiomas (verificado por :func:`placeholder_mismatches`).

Limites
    * ``core/`` não importa este módulo; ``bpy`` é importado de forma preguiçosa e só em
      :func:`register`, :func:`unregister` e :func:`current_locale`.
    * Idiomas suportados: :data:`SUPPORTED_LOCALES`. Idioma desconhecido do Blender cai em
      :data:`DEFAULT_LOCALE`.
    * O scanner estático reconhece apenas literais; f-strings devem ser trocadas por
      ``tr("modelo {campo}", campo=...)``.

CLI::

    python -B -m catalog_anchor.i18n --check [--root PASTA] [--json]

Códigos de saída: ``0`` catálogo completo e código coberto; ``1`` chaves faltantes ou
placeholders incompatíveis; ``2`` uso incorreto; ``3`` fonte ilegível ou com erro de sintaxe.
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import string
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

LOGGER = logging.getLogger(__name__)

#: Idiomas com tradução completa (identificadores do ``bpy.app.translations``; ``zh_HANS`` e ``es``
#: são os nomes que o Blender 5 usa para chinês simplificado e espanhol).
SUPPORTED_LOCALES: Final[tuple[str, ...]] = ("pt_BR", "en_US", "es", "fr_FR", "de_DE", "ja_JP", "zh_HANS")
#: Idiomas cujas traduções vêm de ``locales/<idioma>.json`` (pt_BR e en_US ficam no catálogo ``_ENTRIES``).
JSON_LOCALES: Final[tuple[str, ...]] = ("es", "fr_FR", "de_DE", "ja_JP", "zh_HANS")
#: Pasta com os catálogos JSON dos idiomas adicionais.
LOCALES_DIR: Final[Path] = Path(__file__).resolve().with_name("locales")
#: Idioma usado quando o do Blender é desconhecido ou ``bpy`` não está disponível.
DEFAULT_LOCALE: Final[str] = "pt_BR"
#: Contextos em que cada mensagem é registrada (``*`` = padrão; ``Operator`` = ``bl_label``).
DEFAULT_CONTEXT: Final[str] = "*"
OPERATOR_CONTEXT: Final[str] = "Operator"
#: Nomes de função tratados como chamadas de tradução pelo scanner.
TRANSLATION_FUNCTIONS: Final[frozenset[str]] = frozenset({"tr", "translate", "_"})
#: Pastas (relativas ao pacote) inspecionadas por :func:`check_sources`.
SCANNED_PACKAGES: Final[tuple[str, ...]] = ("operators", "ui")
#: Tamanho máximo de arquivo-fonte lido pelo scanner.
MAX_SOURCE_BYTES: Final[int] = 4 * 1024 * 1024

EXIT_OK: Final[int] = 0
EXIT_MISSING: Final[int] = 1
EXIT_USAGE: Final[int] = 2
EXIT_SOURCE_ERROR: Final[int] = 3

_LABEL_CALLS: Final[frozenset[str]] = frozenset({"label", "operator", "prop", "menu", "popover", "prop_enum"})
_CLASS_ATTRIBUTES: Final[frozenset[str]] = frozenset({"bl_label", "bl_description"})
_REPORT_FUNCTIONS: Final[frozenset[str]] = frozenset({"report"})


class I18nError(Exception):
    """Base dos erros do módulo de internacionalização."""


class I18nCatalogError(I18nError):
    """Catálogo inconsistente (duplicata, tradução vazia, locale ausente)."""


class I18nLocaleError(I18nError, ValueError):
    """Identificador de idioma inválido ou não suportado."""


class I18nFormatError(I18nError, ValueError):
    """Campos ``{campo}`` ausentes ou inválidos ao formatar uma mensagem."""


class I18nRegistrationError(I18nError, RuntimeError):
    """Falha ao registrar/remover as traduções no Blender."""


# --------------------------------------------------------------------------- catálogo

Entry = tuple[str, str, str]


def _en(msgid: str, pt_br: str) -> Entry:
    """Entrada cujo texto-fonte é inglês: ``en_US`` é o próprio ``msgid``."""
    return (msgid, pt_br, msgid)


def _pt(msgid: str, en_us: str) -> Entry:
    """Entrada cujo texto-fonte é português: ``pt_BR`` é o próprio ``msgid``."""
    return (msgid, msgid, en_us)


def _same(msgid: str) -> Entry:
    """Entrada idêntica nos dois idiomas (marcas, siglas, nomes de formato)."""
    return (msgid, msgid, msgid)


#: Cada entrada: ``(msgid, pt_BR, en_US)``.
_ENTRIES: Final[tuple[Entry, ...]] = (
    # ----- painel (ui/panel.py)
    _same("Catalog Anchor"),
    _en("Scene Preflight", "Pré-checagem da cena"),
    _en("Validate Scene", "Validar cena"),
    _en("Validate Selection + Dependencies", "Validar seleção + dependências"),
    _en("Deep Topology Scan", "Varredura profunda de topologia"),
    _en("Single Asset Export", "Exportação de asset único"),
    _pt("Selecionar um asset inclui colisões, LODs e sockets relacionados.",
        "Selecting an asset includes its related collisions, LODs and sockets."),
    _en("Export → Godot · GLB", "Exportar → Godot · GLB"),
    _en("Export → Unity · FBX", "Exportar → Unity · FBX"),
    _en("Export → Unreal · FBX", "Exportar → Unreal · FBX"),
    _en("Export → Web · GLB", "Exportar → Web · GLB"),
    _en("Batch Export", "Exportação em lote"),
    _pt("Cada Collection de primeiro nível é exportada separadamente.",
        "Each top-level Collection is exported separately."),
    _en("Batch → Godot", "Lote → Godot"),
    _en("Batch → Unity", "Lote → Unity"),
    _en("Batch → Unreal", "Lote → Unreal"),
    _en("Batch → Web", "Lote → Web"),
    _en("Last Reports", "Últimos relatórios"),
    _en("Catalog Anchor 1.2.0 · Scene: {scene}", "Catalog Anchor 1.2.0 · Cena: {scene}"),
    # ----- operadores: rótulos e descrições
    _en("Export Selection", "Exportar seleção"),
    _en("Batch Export Collections", "Exportar Collections em lote"),
    _pt("Valida nomenclatura, transforms, geometria, UVs, materiais e dependências",
        "Validates naming, transforms, geometry, UVs, materials and dependencies"),
    _pt("Exporta a seleção e inclui colisões, LODs e sockets relacionados reconhecidos",
        "Exports the selection and includes recognized related collisions, LODs and sockets"),
    _pt("Exporta Collections de primeiro nível como unidades independentes",
        "Exports top-level Collections as independent units"),
    # ----- propriedades
    _en("Selection Only", "Somente a seleção"),
    _en("Include Related Helpers", "Incluir auxiliares relacionados"),
    _pt("Verifica arestas non-manifold e faces degeneradas; pode ser lento",
        "Checks non-manifold edges and degenerate faces; can be slow"),
    _en("Target Profile", "Perfil de destino"),
    _en("Target", "Destino"),
    _en("Format", "Formato"),
    _en("Output Directory", "Pasta de saída"),
    _en("Basename", "Nome-base"),
    _en("Export Animations", "Exportar animações"),
    _en("Block if validation fails", "Bloquear se a validação falhar"),
    _en("Block invalid Collections", "Bloquear Collections inválidas"),
    _en("Overwrite Existing Files", "Sobrescrever arquivos existentes"),
    # ----- itens de enum: destinos e formatos
    _same("Godot"),
    _same("Unity"),
    _same("Unreal"),
    _same("Unreal Engine"),
    _same("Web"),
    _pt("GLB + manifesto; GLTF separado opcional", "GLB + manifest; separate GLTF optional"),
    _pt("FBX padrão; GLB/GLTF quando houver importador no Unity",
        "FBX by default; GLB/GLTF when Unity has an importer"),
    _same("FBX"),
    _same("GLB"),
    _en("Automatic", "Automático"),
    _pt("Formato padrão do perfil", "Default format of the profile"),
    _pt("Formato FBX", "FBX format"),
    _pt("glTF binário autocontido", "Self-contained binary glTF"),
    _en("glTF Separate", "glTF separado"),
    _pt("glTF JSON com recursos externos", "glTF JSON with external resources"),
    # ----- mensagens de relatório dos operadores
    _pt("Nenhum objeto selecionado.", "No object selected."),
    _pt("Não foi possível preparar o escopo da exportação: {exc}", "Could not prepare the export scope: {exc}"),
    _pt("A cena não possui Collections de primeiro nível para exportar.",
        "The scene has no top-level Collections to export."),
    _pt("Catalog Anchor OK — {summary} (perfil {target})", "Catalog Anchor OK — {summary} (profile {target})"),
    _pt("Catalog Anchor encontrou erros — {summary} (ver Text Editor)",
        "Catalog Anchor found errors — {summary} (see Text Editor)"),
    _pt("{message} {status}: {count} arquivo(s){extra}.", "{message} {status}: {count} file(s){extra}."),
    _pt("Batch concluído: {succeeded}/{total} Collections exportadas; {skipped} ignorada(s).",
        "Batch finished: {succeeded}/{total} Collections exported; {skipped} skipped."),
    _pt("Batch parcial: {succeeded}/{total} Collections exportadas. Consulte CatalogAnchor_LastBatchExport.",
        "Partial batch: {succeeded}/{total} Collections exported. See CatalogAnchor_LastBatchExport."),
    _pt("Nenhuma Collection foi exportada. Consulte CatalogAnchor_LastBatchExport.",
        "No Collection was exported. See CatalogAnchor_LastBatchExport."),
    # ----- severidades
    _en("Error", "Erro"),
    _en("Warning", "Aviso"),
    _en("Info", "Informação"),
    _en("Errors", "Erros"),
    _en("Warnings", "Avisos"),
    _en("Infos", "Informações"),
    # ----- preparação assistida (P4-4)
    _en("Assisted Preparation", "Preparação assistida"),
    _en("Prepare Scene (Assisted)", "Preparar cena (assistida)"),
    _en("Preview Fixes", "Pré-visualizar correções"),
    _en("Apply Selected Fixes", "Aplicar correções selecionadas"),
    _en("Undo Last Fixes", "Desfazer últimas correções"),
    _en("Fixes are previewed first and can be undone; validation never changes the scene.",
        "As correções são pré-visualizadas antes e podem ser desfeitas; a validação nunca altera a cena."),
    _en("Nothing to fix.", "Nada a corrigir."),
    _en("Fixes applied: {count}.", "Correções aplicadas: {count}."),
    _en("Fixes reverted: {count}.", "Correções desfeitas: {count}."),
    _en("Apply Transforms", "Aplicar transformações"),
    _en("Fix Names", "Corrigir nomes"),
    _en("Remove Empty Material Slots", "Remover slots de material vazios"),
    # ----- visualizador de relatório (P4-3)
    _en("Report Viewer", "Visualizador de relatório"),
    _en("Open Report Viewer", "Abrir visualizador de relatório"),
    _en("Filter by Severity", "Filtrar por severidade"),
    _en("Search Issues", "Buscar issues"),
    _en("Go to Object", "Ir ao objeto"),
    _en("No issues.", "Nenhuma issue."),
    _en("No issues match the filter.", "Nenhuma issue corresponde ao filtro."),
    _en("Export HTML Report", "Exportar relatório HTML"),
    _en("HTML report saved to {path}", "Relatório HTML salvo em {path}"),
    _en("Object not found: {name}", "Objeto não encontrado: {name}"),
    # ----- asset browser (P6-2)
    _en("Asset Browser", "Navegador de assets"),
    _en("Mark as Asset", "Marcar como asset"),
    _en("Asset Catalog", "Catálogo de assets"),
    _en("Generate Thumbnail", "Gerar miniatura"),
    _en("Assets marked: {count}.", "Assets marcados: {count}."),
    _en("Only validated exports are marked as assets.", "Somente exportações validadas são marcadas como assets."),
    # ----- snapshot pré-export (P4-5)
    _en("Snapshot Before Export", "Snapshot antes da exportação"),
    _en("Create Snapshot", "Criar snapshot"),
    _en("Version Suffix", "Sufixo de versão"),
    _en("Timestamp", "Data e hora"),
    _en("Snapshot saved: {name}", "Snapshot salvo: {name}"),
    _en("Snapshot failed: {reason}", "Falha no snapshot: {reason}"),
    # ----- cópia temporária (P4-1)
    _en("Work on Temporary Copy", "Trabalhar em cópia temporária"),
    _en("Keep Temporary Copy", "Manter cópia temporária"),
    _en("The scene is copied to a temporary file; the original is never modified.",
        "A cena é copiada para um arquivo temporário; o original nunca é modificado."),
    _en("Temporary copy created: {path}", "Cópia temporária criada: {path}"),
    _en("Temporary copy removed.", "Cópia temporária removida."),
    # ----- formatos e perfis novos
    _same("OBJ"),
    _same("USD"),
    _same("Wavefront OBJ"),
    _same("Universal Scene Description"),
    _same("Mobile"),
    _en("Web Product", "Produto web"),
    _en("Lightweight GLB for mobile devices", "GLB leve para dispositivos móveis"),
    _en("GLB tuned for web product viewers", "GLB ajustado para visualizadores de produto na web"),
    _en("Wavefront OBJ geometry and materials", "Geometria e materiais Wavefront OBJ"),
    _en("USD interchange file", "Arquivo de intercâmbio USD"),
    # ----- ações gerais
    _en("Export", "Exportar"),
    _en("Validate", "Validar"),
    _en("Cancel", "Cancelar"),
    _en("Close", "Fechar"),
    _en("Retry", "Tentar novamente"),
    _en("Language", "Idioma"),
    # ----- integração final (preset, orçamento, preparação, relatório HTML)
    _en("Config Preset", "Preset de configuração"),
    _en("Default", "Padrão"),
    _pt("Sem preset de configuração", "No configuration preset"),
    _en("Exporter", "Exportador"),
    _pt("Escolhe pelo formato", "Chosen from the format"),
    _en("Max Triangles", "Máx. de triângulos"),
    _en("Max Materials", "Máx. de materiais"),
    _en("Max Texture Size", "Tamanho máx. de textura"),
    _pt("0 herda do perfil/preset", "0 inherits from the profile/preset"),
    _en("Material Sidecar JSON", "JSON sidecar de materiais"),
    _en("Verify glTF", "Verificar glTF"),
    _en("Khronos Validator", "Validador Khronos"),
    _pt("Usa o gltf_validator se instalado", "Uses gltf_validator when installed"),
    _en("HTML Report", "Relatório HTML"),
    _en("Open HTML Report", "Abrir relatório HTML"),
    _en("Report Path", "Caminho do relatório"),
    _pt("Abre no navegador o último relatório HTML navegável gerado pela exportação",
        "Opens the latest browsable HTML report generated by the export in the browser"),
    _pt("Nenhum relatório HTML encontrado. Exporte com a opção HTML Report ativa.",
        "No HTML report found. Export with the HTML Report option enabled."),
    _en("Preview Preparation (Dry Run)", "Prévia da preparação (simulação)"),
    _en("Prepare Assets...", "Preparar assets..."),
    _en("Prepare Assets", "Preparar assets"),
    _en("Undo Preparation", "Desfazer preparação"),
    _en("Steps", "Passos"),
    _en("Dry Run (preview only)", "Simulação (somente prévia)"),
    _en("I understand this modifies the scene", "Entendo que isto modifica a cena"),
    _pt("Mostra (dry-run) ou aplica correções assistidas na seleção; a aplicação é opt-in e reversível",
        "Shows (dry run) or applies assisted fixes to the selection; applying is opt-in and reversible"),
    _pt("Reverte a última preparação assistida aplicada", "Reverts the last assisted preparation applied"),
    _pt("Confirme a modificação da cena ou use o dry-run.", "Confirm the scene modification or use the dry run."),
    _pt("Escolha ao menos um passo de preparação.", "Choose at least one preparation step."),
    _pt("Não há preparação para reverter.", "There is no preparation to revert."),
    # ----- lote com progresso, subprocesso e nova tentativa (P4-1)
    _en("Batch Export with Progress", "Exportação em lote com progresso"),
    _pt("Exporta as Collections em subprocesso sobre uma cópia da cena, com progresso, cancelamento e nova tentativa",
        "Exports the Collections in a subprocess over a copy of the scene, with progress, cancel and retry"),
    _en("Batch with Progress", "Lote com progresso"),
    _en("Batch with Progress...", "Lote com progresso..."),
    _en("Runs in a background Blender on a copy of the scene. ESC cancels.",
        "Roda num Blender em segundo plano, sobre uma cópia da cena. ESC cancela."),
    _en("Monitor Batch Export", "Acompanhar exportação em lote"),
    _pt("Acompanha o lote em andamento (ESC cancela)", "Follows the batch in progress (ESC cancels)"),
    _en("Cancel Batch", "Cancelar lote"),
    _pt("Cancela o lote em andamento; as Collections já exportadas permanecem",
        "Cancels the batch in progress; Collections already exported remain"),
    _en("Retry Failed Collections", "Tentar de novo as Collections com falha"),
    _pt("Repete só as Collections que falharam ou foram canceladas no último lote",
        "Repeats only the Collections that failed or were cancelled in the last batch"),
    _en("Batch running: {done}/{total} — {current}", "Lote em andamento: {done}/{total} — {current}"),
    _pt("Já existe um lote em andamento; cancele-o ou aguarde o fim.", "A batch is already running; cancel it or wait for it to finish."),
    _pt("Cancelado pelo usuário.", "Cancelled by the user."),
    _pt("O subprocesso do lote encerrou com código {code} antes de concluir.",
        "The batch subprocess exited with code {code} before finishing."),
    _pt("Subprocesso encerrou antes desta Collection.", "The subprocess exited before this Collection."),
    _pt("Modo de aviso inválido: {mode}.", "Invalid notification mode: {mode}."),
    _pt("Collection não encontrada na cena: {names}.", "Collection not found in the scene: {names}."),
    _pt("Não foi possível iniciar o lote: {reason}", "Could not start the batch: {reason}"),
    _pt("Nenhum lote em andamento.", "No batch in progress."),
    _pt("Nenhuma Collection falhou no último lote.", "No Collection failed in the last batch."),
    _pt("Subprocesso do lote falhou: {detail}", "The batch subprocess failed: {detail}"),
    _pt("GLB + manifesto", "GLB + manifest"),
    # ----- aviso ao fim do lote (P4-2)
    _en("None", "Nenhum"),
    _en("Toast", "Popup"),
    _en("Sound", "Som"),
    _en("Toast and Sound", "Popup e som"),
    _pt("Nenhum aviso ao fim (padrão)", "No notice at the end (default)"),
    _pt("Popup breve ao fim do lote", "Short popup at the end of the batch"),
    _pt("Som curto ao fim do lote", "Short sound at the end of the batch"),
    _pt("Popup e som ao fim do lote", "Popup and sound at the end of the batch"),
    _en("Notify When Done", "Avisar ao terminar"),
    _pt("Opt-in: sem aviso por padrão", "Opt-in: no notice by default"),
    _pt("Batch cancelado: {succeeded}/{total} Collections exportadas; {cancelled} não foram executadas.",
        "Batch cancelled: {succeeded}/{total} Collections exported; {cancelled} were not run."),
    # ----- exportação por cópias temporárias e escopo avançado (P2-14, P3-8)
    _en("Export From Temporary Copy", "Exportar a partir de cópia temporária"),
    _en("Export From Temporary Copy...", "Exportar a partir de cópia temporária..."),
    _pt("Exporta a seleção a partir de cópias temporárias: a cena original não muda e os pivôs valem só para as cópias",
        "Exports the selection from temporary copies: the original scene does not change and pivots apply only to the copies"),
    _en("Temporary Copy & Scope", "Cópia temporária e escopo"),
    _en("Temporary copies never change the original scene.", "Cópias temporárias nunca alteram a cena original."),
    _en("Pivot", "Pivô"),
    _en("Keep Pivot", "Manter pivô"),
    _pt("Mantém o pivô original", "Keeps the original pivot"),
    _en("Bounding Box Center", "Centro da caixa delimitadora"),
    _pt("Pivô no centro da caixa delimitadora", "Pivot at the bounding box center"),
    _en("Bottom Center", "Centro da base"),
    _pt("Pivô no centro da base", "Pivot at the bottom center"),
    _en("World Origin", "Origem do mundo"),
    _pt("Pivô na origem do mundo", "Pivot at the world origin"),
    _en("Keep Original Names", "Manter nomes originais"),
    _pt("As cópias assumem os nomes dos originais durante a exportação", "Copies take the original names during export"),
    _pt("Configuração inválida: {exc}", "Invalid configuration: {exc}"),
    _pt("Não foi possível exportar a partir de cópias temporárias: {exc}", "Could not export from temporary copies: {exc}"),
    _pt("; dependências incluídas: {count}", "; dependencies included: {count}"),
    _pt("Escopo inválido: {reason}", "Invalid scope: {reason}"),
    _pt("Nenhum objeto corresponde ao escopo.", "No object matches the scope."),
    _pt("Escopo: {count} objeto(s) selecionado(s).", "Scope: {count} object(s) selected."),
    _en("Tags", "Tags"),
    _pt("Separadas por vírgula; aceita * e ?", "Comma-separated; accepts * and ?"),
    _en("Collections", "Collections"),
    _pt("Separadas por vírgula; inclui subcollections", "Comma-separated; includes subcollections"),
    _en("Custom Property", "Propriedade customizada"),
    _pt("chave, chave=valor ou chave!=valor", "key, key=value or key!=value"),
    _en("Tag Match", "Casamento de tags"),
    _en("Any Tag", "Qualquer tag"),
    _pt("Qualquer uma das tags", "Any of the tags"),
    _en("All Tags", "Todas as tags"),
    _pt("Todas as tags", "All of the tags"),
    _en("Combine", "Combinar"),
    _en("All Selectors", "Todos os seletores"),
    _pt("Interseção dos seletores", "Intersection of the selectors"),
    _en("Any Selector", "Qualquer seletor"),
    _pt("União dos seletores", "Union of the selectors"),
    _en("Include Children", "Incluir filhos"),
    _en("Preview Scope", "Prévia do escopo"),
    _en("Preview Scope...", "Prévia do escopo..."),
    _pt("Mostra quais objetos o escopo avançado pega, sem exportar, e por quê",
        "Shows which objects the advanced scope picks, without exporting, and why"),
    _en("Export Scope", "Exportar escopo"),
    _en("Export Scope...", "Exportar escopo..."),
    _pt("Exporta os objetos que casam com o escopo avançado (tags, collections, propriedade, seleção)",
        "Exports the objects that match the advanced scope (tags, collections, property, selection)"),
    # ----- visualizador de relatório: lista e "ir ao objeto" (P4-3)
    _en("Load Report", "Carregar relatório"),
    _pt("Carrega as issues da última validação na lista navegável", "Loads the issues of the last validation into the browsable list"),
    _pt("Nenhum relatório de validação. Rode Validate Scene primeiro.", "No validation report. Run Validate Scene first."),
    _pt("Issues carregadas: {count}.", "Issues loaded: {count}."),
    _pt("Seleciona o objeto da issue, torna-o ativo e enquadra-o no viewport",
        "Selects the issue's object, makes it active and frames it in the viewport"),
    _pt("Objeto oculto no View Layer: {name}", "Object hidden in the View Layer: {name}"),
    _en("All Severities", "Todas as severidades"),
    _en("Level", "Nível"),
    _en("Code", "Código"),
    _en("Message", "Mensagem"),
    _en("Path", "Caminho"),
    _en("Object", "Objeto"),
    _en("Issue Index", "Índice da issue"),
    # ----- marcação visual de materiais problemáticos (P4-7)
    _en("Material Problems", "Materiais com problema"),
    _en("Mark Problem Materials", "Marcar materiais com problema"),
    _pt("Desenha frames vermelhos em volta dos nós dos materiais com problemas; reversível e sem alterar valores",
        "Draws red frames around the nodes of materials with problems; reversible and without changing values"),
    _en("Clear Material Marks", "Limpar marcas de materiais"),
    _pt("Remove só os frames criados pela marcação de materiais; o restante da cena não muda",
        "Removes only the frames created by material marking; the rest of the scene is unchanged"),
    _same("Catalog Anchor: {codes}"),
    _pt("Nenhum material com problema para marcar.", "No problem material to mark."),
    _pt("Sem nós para marcar: {names}", "No nodes to mark: {names}"),
    _pt("Materiais marcados: {count}.", "Materials marked: {count}."),
    _pt("Marcas removidas: {count}.", "Marks removed: {count}."),
    # ----- exportação: snapshot pré-export (P4-5) e relatório BOM em PDF (P4-8)
    _en("Pre-export Snapshot", "Snapshot pré-exportação"),
    _en("Off", "Desligado"),
    _en("Version _vNNN", "Versão _vNNN"),
    _en("Deduplicated store", "Armazenamento deduplicado"),
    _en("PDF BOM Report", "Relatório BOM em PDF"),
    _pt("Não grava snapshot do .blend antes do export", "Does not save a snapshot of the .blend before exporting"),
    _pt("Grava <nome>_vNNN.blend na pasta _snapshots (opt-in)", "Writes <name>_vNNN.blend in the _snapshots folder (opt-in)"),
    _pt("Grava <nome>_AAAAMMDD-HHMMSS.blend na pasta _snapshots (opt-in)", "Writes <name>_YYYYMMDD-HHMMSS.blend in the _snapshots folder (opt-in)"),
    _pt(
        "Grava o conteúdo uma vez em _snapshots/store com índice de versões (opt-in)",
        "Stores the content once in _snapshots/store, with a version index (opt-in)",
    ),
    _pt("Gera <base>.<alvo>.bom.pdf (sem dependências)", "Generates <base>.<target>.bom.pdf (no dependencies)"),
)


def load_locale_files(directory: Path = LOCALES_DIR) -> tuple[dict[str, dict[str, str]], tuple[str, ...]]:
    """Lê os catálogos JSON (``locales/<idioma>.json``) dos idiomas adicionais.

    Arquivo ausente, ilegível ou com valores não textuais não derruba a interface: o idioma
    afetado cai no inglês, e o problema aparece em :data:`LOCALE_FILE_PROBLEMS`, nos testes e na CLI.

    Args:
        directory: Pasta com os arquivos ``<idioma>.json``.

    Returns:
        ``({idioma: {msgid: texto}}, problemas)``.
    """
    translations: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    for locale in JSON_LOCALES:
        path = directory / f"{locale}.json"
        if not path.is_file():
            problems.append(f"{locale}: arquivo {path.name} ausente em {directory}.")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{locale}: {path.name} ilegível: {exc}.")
            continue
        if not isinstance(data, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in data.items()):
            problems.append(f"{locale}: {path.name} deve ser um objeto JSON com textos {{msgid: tradução}}.")
            continue
        translations[locale] = data
    return translations, tuple(problems)


def _build_catalog(entries: Iterable[Entry], extra: Mapping[str, Mapping[str, str]] | None = None) -> Mapping[str, Mapping[str, str]]:
    """Valida e indexa as entradas por ``msgid``; idiomas adicionais vêm de ``extra`` (ausente = vazio).

    Raises:
        I18nCatalogError: ``msgid`` vazio/duplicado ou tradução pt_BR/en_US vazia.
    """
    catalog: dict[str, Mapping[str, str]] = {}
    extra_maps = extra or {}
    for msgid, pt_br, en_us in entries:
        if not msgid or not msgid.strip():
            raise I18nCatalogError("O catálogo contém um msgid vazio.")
        if msgid in catalog:
            raise I18nCatalogError(f"msgid duplicado no catálogo: {msgid!r}.")
        base = {"pt_BR": pt_br, "en_US": en_us}
        for locale, text in base.items():
            if not isinstance(text, str) or not text.strip():
                raise I18nCatalogError(f"Tradução {locale} vazia para {msgid!r}.")
        translations = {locale: base.get(locale, str(extra_maps.get(locale, {}).get(msgid, ""))) for locale in SUPPORTED_LOCALES}
        catalog[msgid] = MappingProxyType(translations)
    return MappingProxyType(catalog)


def _orphan_locale_keys(extra: Mapping[str, Mapping[str, str]], entries: Iterable[Entry]) -> tuple[str, ...]:
    known = {msgid for msgid, _pt, _en in entries}
    return tuple(
        f"{locale}: msgid sem entrada no catálogo: {key!r}."
        for locale, mapping in sorted(extra.items())
        for key in sorted(set(mapping) - known)
    )


_EXTRA_TRANSLATIONS, _FILE_PROBLEMS = load_locale_files()
#: Problemas dos catálogos JSON (arquivo ausente, JSON inválido, chave órfã). Vazio quando tudo confere.
LOCALE_FILE_PROBLEMS: Final[tuple[str, ...]] = _FILE_PROBLEMS + _orphan_locale_keys(_EXTRA_TRANSLATIONS, _ENTRIES)

#: Catálogo somente leitura: ``msgid -> {locale: texto}``.
CATALOG: Final[Mapping[str, Mapping[str, str]]] = _build_catalog(_ENTRIES, _EXTRA_TRANSLATIONS)


# --------------------------------------------------------------------------- idioma

def normalize_locale(value: str) -> str:
    """Normaliza um identificador de idioma para um de :data:`SUPPORTED_LOCALES`.

    Aceita ``pt-BR``, ``pt``, ``pt_PT``, ``PT_br``, ``en``, ``en-GB`` etc.

    Args:
        value: Identificador informado.

    Returns:
        ``pt_BR`` ou ``en_US``.

    Raises:
        I18nLocaleError: Valor vazio, não textual ou de idioma sem tradução.
    """
    if not isinstance(value, str) or not value.strip():
        raise I18nLocaleError(f"Idioma inválido: {value!r}; use um de {', '.join(SUPPORTED_LOCALES)}.")
    normalized = value.strip().replace("-", "_").split(".", 1)[0].split("@", 1)[0]
    for locale in SUPPORTED_LOCALES:
        if normalized.casefold() == locale.casefold():
            return locale
    language = normalized.split("_", 1)[0].casefold()
    for locale in SUPPORTED_LOCALES:
        if locale.split("_", 1)[0].casefold() == language:
            return locale
    raise I18nLocaleError(f"Idioma não suportado: {value!r}; use um de {', '.join(SUPPORTED_LOCALES)}.")


def current_locale(bpy_module: Any = None) -> str:
    """Idioma efetivo da interface do Blender, limitado aos suportados.

    ``DEFAULT`` (seguir o sistema) usa ``bpy.app.translations.locale``. Sem ``bpy``, ou
    com idioma não suportado, retorna :data:`DEFAULT_LOCALE`. Nunca levanta exceção, pois
    é chamada durante o desenho da interface.

    Args:
        bpy_module: Módulo ``bpy`` (ou fake de teste); ``None`` importa de forma preguiçosa.

    Returns:
        ``pt_BR`` ou ``en_US``.
    """
    bpy = bpy_module if bpy_module is not None else _import_bpy()
    if bpy is None:
        return DEFAULT_LOCALE
    try:
        language = str(bpy.context.preferences.view.language)
        if language == "DEFAULT":
            language = str(bpy.app.translations.locale)
    except AttributeError:
        return DEFAULT_LOCALE
    try:
        return normalize_locale(language or DEFAULT_LOCALE)
    except I18nLocaleError:
        return DEFAULT_LOCALE


def _import_bpy() -> Any:
    try:
        import bpy  # type: ignore[import-not-found]
    except ImportError:
        return None
    return bpy


# --------------------------------------------------------------------------- tradução

def format_fields(msgid: str) -> frozenset[str]:
    """Nomes dos campos ``{campo}`` de um modelo de mensagem.

    Args:
        msgid: Texto com ``{campo}``; ``{{`` e ``}}`` são literais.

    Returns:
        Conjunto de nomes (vazio se não há campos).

    Raises:
        I18nFormatError: Chaves desbalanceadas, campos posicionais ou com atributos.
    """
    names: set[str] = set()
    try:
        for _literal, name, _spec, _conversion in string.Formatter().parse(msgid):
            if name is None:
                continue
            if not name.isidentifier():
                raise I18nFormatError(f"Campo inválido {{{name}}} em {msgid!r}; use apenas {{nome}}.")
            names.add(name)
    except ValueError as exc:
        raise I18nFormatError(f"Modelo de mensagem inválido {msgid!r}: {exc}.") from exc
    return frozenset(names)


def translate(msgid: str, locale: str | None = None, /, **fields: Any) -> str:
    """Traduz ``msgid`` e preenche os campos.

    Mensagens fora do catálogo são devolvidas como estão (formatadas), com um aviso de
    depuração; assim, texto novo nunca quebra a interface.

    Args:
        msgid: Texto-fonte, como em :data:`CATALOG`.
        locale: Idioma de destino; ``None`` usa :data:`DEFAULT_LOCALE`.
        **fields: Valores dos campos ``{campo}``.

    Returns:
        Texto traduzido e formatado.

    Raises:
        I18nLocaleError: Idioma não suportado.
        I18nFormatError: Campo obrigatório ausente em ``fields`` ou modelo inválido.
    """
    selected = normalize_locale(locale) if locale is not None else DEFAULT_LOCALE
    entry = CATALOG.get(msgid)
    if entry is None:
        LOGGER.debug("Mensagem fora do catálogo i18n: %r", msgid)
        text = msgid
    else:
        # Tradução ainda não escrita para o idioma cai no inglês (o teste de chaves faltantes a aponta).
        text = entry[selected] or entry["en_US"]
    if not fields and "{" not in text and "}" not in text:
        return text
    needed = format_fields(text)
    missing = sorted(needed - fields.keys())
    if missing:
        raise I18nFormatError(f"Faltam campos {', '.join(missing)} para formatar {msgid!r}.")
    try:
        return text.format_map(fields)
    except (ValueError, IndexError, AttributeError) as exc:
        raise I18nFormatError(f"Não foi possível formatar {msgid!r}: {exc}.") from exc


def tr(msgid: str, /, **fields: Any) -> str:
    """Traduz para o idioma atual do Blender; seguro para uso em ``draw``/``report``.

    Diferente de :func:`translate`, nunca levanta: em caso de erro de formatação registra
    um aviso e devolve o texto sem campos substituídos.

    Args:
        msgid: Texto-fonte do catálogo.
        **fields: Valores dos campos ``{campo}``.

    Returns:
        Texto traduzido.
    """
    try:
        return translate(msgid, current_locale(), **fields)
    except I18nError as exc:
        LOGGER.warning("Falha ao traduzir %r: %s", msgid, exc)
        return msgid


# --------------------------------------------------------------------------- checagens puras

def missing_translations(
    catalog: Mapping[str, Mapping[str, str]] | None = None,
    locales: Sequence[str] = SUPPORTED_LOCALES,
) -> dict[str, tuple[str, ...]]:
    """Chaves sem tradução (ausente, vazia ou só espaços) por idioma.

    Args:
        catalog: Catálogo a verificar; padrão :data:`CATALOG`.
        locales: Idiomas exigidos.

    Returns:
        ``{locale: msgids ordenados}`` apenas para idiomas com falta; vazio se completo.
    """
    source = CATALOG if catalog is None else catalog
    result: dict[str, tuple[str, ...]] = {}
    for locale in locales:
        missing = tuple(sorted(
            msgid for msgid, translations in source.items()
            if not str(translations.get(locale, "")).strip()
        ))
        if missing:
            result[locale] = missing
    return result


def placeholder_mismatches(
    catalog: Mapping[str, Mapping[str, str]] | None = None,
    locales: Sequence[str] = SUPPORTED_LOCALES,
) -> tuple[str, ...]:
    """Descreve entradas cujos campos ``{campo}`` divergem do ``msgid`` ou entre idiomas.

    Args:
        catalog: Catálogo a verificar; padrão :data:`CATALOG`.
        locales: Idiomas comparados.

    Returns:
        Mensagens acionáveis, ordenadas; vazio se todos os campos coincidem.
    """
    source = CATALOG if catalog is None else catalog
    problems: list[str] = []
    for msgid in sorted(source):
        try:
            expected = format_fields(msgid)
        except I18nFormatError as exc:
            problems.append(str(exc))
            continue
        for locale in locales:
            text = source[msgid].get(locale)
            if not text:
                continue
            try:
                found = format_fields(text)
            except I18nFormatError as exc:
                problems.append(f"[{locale}] {exc}")
                continue
            if found != expected:
                problems.append(
                    f"[{locale}] {msgid!r}: campos {sorted(found)} diferem dos esperados {sorted(expected)}."
                )
    return tuple(problems)


def find_missing_keys(
    used: Iterable[str],
    catalog: Mapping[str, Mapping[str, str]] | None = None,
) -> tuple[str, ...]:
    """Textos usados no código que não existem no catálogo.

    Args:
        used: Textos-fonte encontrados (ex.: por :func:`extract_ui_strings`).
        catalog: Catálogo de referência; padrão :data:`CATALOG`.

    Returns:
        Textos ausentes, únicos e ordenados.
    """
    source = CATALOG if catalog is None else catalog
    return tuple(sorted({text for text in used if text not in source}))


def _is_translatable(text: str) -> bool:
    return any(char.isalpha() for char in text)


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _constant_text(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _collect_enum_items(node: ast.AST | None, found: set[str]) -> None:
    if not isinstance(node, (ast.Tuple, ast.List)):
        return
    for item in node.elts:
        if isinstance(item, (ast.Tuple, ast.List)) and len(item.elts) >= 3:
            for position in (1, 2):
                text = _constant_text(item.elts[position])
                if text:
                    found.add(text)


def extract_ui_strings(source: str, filename: str = "<string>") -> frozenset[str]:
    """Extrai, por análise estática, os textos de interface literais de um módulo.

    Reconhece: ``bl_label``/``bl_description``; ``text=`` em ``label``/``operator``/
    ``prop``/``menu``/``popover``; ``name=``/``description=``/``items=`` de propriedades
    ``*Property``; tuplas ``(id, nome, descrição, ...)`` atribuídas a nomes terminados em
    ``_ITEMS``; o segundo argumento de ``report``; e o primeiro de ``tr``/``translate``/``_``.
    f-strings e valores não literais são ignorados.

    Args:
        source: Código-fonte Python.
        filename: Nome usado em mensagens de erro.

    Returns:
        Conjunto de textos que contêm ao menos uma letra.

    Raises:
        SyntaxError: ``source`` não é Python válido.
    """
    tree = ast.parse(source, filename=filename)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id in _CLASS_ATTRIBUTES:
                    text = _constant_text(node.value)
                    if text:
                        found.add(text)
                elif target.id.upper().endswith("_ITEMS"):
                    _collect_enum_items(node.value, found)
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name in TRANSLATION_FUNCTIONS and node.args:
                text = _constant_text(node.args[0])
                if text:
                    found.add(text)
            elif name in _REPORT_FUNCTIONS and len(node.args) >= 2:
                text = _constant_text(node.args[1])
                if text:
                    found.add(text)
            for keyword in node.keywords:
                if keyword.arg is None:
                    continue
                if keyword.arg == "text" and name in _LABEL_CALLS:
                    text = _constant_text(keyword.value)
                elif keyword.arg in {"name", "description"} and name.endswith("Property"):
                    text = _constant_text(keyword.value)
                elif keyword.arg == "items" and name.endswith("Property"):
                    _collect_enum_items(keyword.value, found)
                    continue
                else:
                    continue
                if text:
                    found.add(text)
    return frozenset(text for text in found if _is_translatable(text))


# --------------------------------------------------------------------------- verificação do código

@dataclass(frozen=True)
class I18nCheckReport:
    """Resultado de :func:`check_sources`.

    Attributes:
        entries: Quantidade de mensagens no catálogo.
        locales: Idiomas verificados.
        files_scanned: Arquivos ``.py`` inspecionados (caminhos relativos, ordenados).
        missing_translations: Idioma -> msgids sem tradução.
        placeholder_problems: Divergências de campos.
        uncovered: Arquivo -> textos de interface fora do catálogo.
    """

    entries: int
    locales: tuple[str, ...]
    files_scanned: tuple[str, ...] = ()
    missing_translations: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    placeholder_problems: tuple[str, ...] = ()
    uncovered: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """``True`` quando não há chaves faltantes nem campos divergentes."""
        return not (self.missing_translations or self.placeholder_problems or self.uncovered)

    def to_dict(self) -> dict[str, Any]:
        """Representação JSON determinística."""
        return {
            "ok": self.ok,
            "entries": self.entries,
            "locales": list(self.locales),
            "files_scanned": list(self.files_scanned),
            "missing_translations": {key: list(value) for key, value in sorted(self.missing_translations.items())},
            "placeholder_problems": list(self.placeholder_problems),
            "uncovered": {key: list(value) for key, value in sorted(self.uncovered.items())},
        }


def _read_source(path: Path) -> str:
    size = path.stat().st_size
    if size > MAX_SOURCE_BYTES:
        raise I18nError(f"O arquivo {path} excede {MAX_SOURCE_BYTES // (1024 * 1024)} MiB.")
    return path.read_bytes().decode("utf-8-sig")


def check_sources(
    package_root: str | Path | None = None,
    *,
    catalog: Mapping[str, Mapping[str, str]] | None = None,
    packages: Sequence[str] = SCANNED_PACKAGES,
    locales: Sequence[str] = SUPPORTED_LOCALES,
) -> I18nCheckReport:
    """Confere o catálogo e a cobertura dos textos de ``operators/`` e ``ui/``.

    Args:
        package_root: Pasta do pacote ``catalog_anchor``; padrão a deste módulo.
        catalog: Catálogo de referência; padrão :data:`CATALOG`.
        packages: Subpastas inspecionadas (inexistentes são ignoradas).
        locales: Idiomas exigidos.

    Returns:
        Relatório imutável.

    Raises:
        I18nError: Arquivo ilegível, grande demais ou com erro de sintaxe.
    """
    root = Path(package_root) if package_root is not None else Path(__file__).resolve().parent
    source = CATALOG if catalog is None else catalog
    scanned: list[str] = []
    uncovered: dict[str, tuple[str, ...]] = {}
    for package in packages:
        folder = root / package
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            try:
                strings = extract_ui_strings(_read_source(path), relative)
            except SyntaxError as exc:
                raise I18nError(f"Erro de sintaxe em {relative}: linha {exc.lineno}: {exc.msg}.") from exc
            except (OSError, UnicodeDecodeError) as exc:
                raise I18nError(f"Não foi possível ler {relative}: {exc}.") from exc
            scanned.append(relative)
            missing = find_missing_keys(strings, source)
            if missing:
                uncovered[relative] = missing
    return I18nCheckReport(
        entries=len(source),
        locales=tuple(locales),
        files_scanned=tuple(scanned),
        missing_translations=missing_translations(source, locales),
        placeholder_problems=placeholder_mismatches(source, locales),
        uncovered=uncovered,
    )


# --------------------------------------------------------------------------- integração com o Blender

def build_translations_dict(
    catalog: Mapping[str, Mapping[str, str]] | None = None,
    locales: Sequence[str] = SUPPORTED_LOCALES,
    contexts: Sequence[str] = (DEFAULT_CONTEXT, OPERATOR_CONTEXT),
) -> dict[str, dict[tuple[str, str], str]]:
    """Monta o dicionário ``{locale: {(contexto, msgid): texto}}`` de ``bpy.app.translations``.

    Traduções idênticas ao ``msgid`` são omitidas (o Blender já exibe o ``msgid``).

    Args:
        catalog: Catálogo; padrão :data:`CATALOG`.
        locales: Idiomas incluídos.
        contexts: Contextos sob os quais cada mensagem é registrada.

    Returns:
        Dicionário pronto para ``bpy.app.translations.register``.

    Raises:
        I18nCatalogError: Tradução ausente em algum idioma pedido.
    """
    source = CATALOG if catalog is None else catalog
    absent = missing_translations(source, locales)
    if absent:
        locale, keys = next(iter(absent.items()))
        raise I18nCatalogError(f"Catálogo incompleto para {locale}: {len(keys)} chave(s), ex.: {keys[0]!r}.")
    result: dict[str, dict[tuple[str, str], str]] = {}
    for locale in locales:
        table: dict[tuple[str, str], str] = {}
        for msgid, translations in source.items():
            text = translations[locale]
            if text == msgid:
                continue
            for context in contexts:
                table[(context, msgid)] = text
        result[locale] = table
    return result


_REGISTERED: set[str] = set()


def _module_name() -> str:
    return __package__ or "catalog_anchor"


def _translations_api(bpy_module: Any) -> Any | None:
    bpy = bpy_module if bpy_module is not None else _import_bpy()
    if bpy is None:
        return None
    return getattr(getattr(bpy, "app", None), "translations", None)


def register(bpy_module: Any = None, *, module_name: str | None = None) -> bool:
    """Registra as traduções no Blender; idempotente.

    Args:
        bpy_module: Módulo ``bpy`` ou fake de teste (``None`` importa preguiçosamente).
        module_name: Identificador do add-on; padrão o nome do pacote.

    Returns:
        ``True`` se registrou; ``False`` quando não há ``bpy``/i18n (host Python puro ou
        Blender sem suporte a tradução).

    Raises:
        I18nCatalogError: Catálogo incompleto.
        I18nRegistrationError: O Blender recusou o registro.
    """
    api = _translations_api(bpy_module)
    if api is None:
        LOGGER.info("bpy.app.translations indisponível; traduções não registradas.")
        return False
    name = module_name or _module_name()
    translations = build_translations_dict()
    if name in _REGISTERED:
        _remove(api, name)
    try:
        api.register(name, translations)
    except (ValueError, RuntimeError, TypeError) as exc:
        raise I18nRegistrationError(f"O Blender recusou as traduções de {name!r}: {exc}") from exc
    _REGISTERED.add(name)
    return True


def _remove(api: Any, name: str) -> bool:
    try:
        api.unregister(name)
    except (ValueError, RuntimeError, KeyError) as exc:
        LOGGER.debug("Traduções de %r já removidas: %s", name, exc)
        _REGISTERED.discard(name)
        return False
    _REGISTERED.discard(name)
    return True


def unregister(bpy_module: Any = None, *, module_name: str | None = None) -> bool:
    """Remove as traduções registradas; idempotente (nunca levanta se já removidas).

    Args:
        bpy_module: Módulo ``bpy`` ou fake de teste.
        module_name: Identificador usado em :func:`register`.

    Returns:
        ``True`` se havia traduções e foram removidas; ``False`` caso contrário.
    """
    api = _translations_api(bpy_module)
    name = module_name or _module_name()
    if api is None:
        _REGISTERED.discard(name)
        return False
    if name not in _REGISTERED:
        return False
    return _remove(api, name)


# --------------------------------------------------------------------------- CLI

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.i18n",
        description="Verifica o catálogo i18n (pt_BR/en_US) e a cobertura dos textos de operators/ e ui/.",
        epilog=(
            "Códigos de saída: 0 completo; 1 chaves faltantes ou campos divergentes; "
            "2 uso incorreto; 3 fonte ilegível ou com erro de sintaxe."
        ),
    )
    parser.add_argument("--check", action="store_true", help="Executa a verificação (padrão).")
    parser.add_argument("--root", type=Path, help="Pasta do pacote catalog_anchor (padrão: a deste módulo).")
    parser.add_argument("--json", action="store_true", help="Imprime o relatório em JSON.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI; retorna o código de saída documentado no módulo."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse encerra com 0 (--help) ou 2 (uso incorreto)
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    root = args.root
    if root is not None and not root.is_dir():
        print(f"erro: {root} não é uma pasta.", file=sys.stderr)
        return EXIT_USAGE
    try:
        report = check_sources(root)
    except I18nError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return EXIT_SOURCE_ERROR
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(
            f"i18n: {report.entries} mensagens, {len(report.files_scanned)} arquivo(s) verificado(s), "
            f"{'OK' if report.ok else 'PROBLEMAS'}."
        )
        for locale, keys in sorted(report.missing_translations.items()):
            print(f"  [{locale}] sem tradução: {', '.join(repr(key) for key in keys)}")
        for problem in report.placeholder_problems:
            print(f"  campos: {problem}")
        for relative, keys in sorted(report.uncovered.items()):
            print(f"  {relative}: fora do catálogo: {', '.join(repr(key) for key in keys)}")
    return EXIT_OK if report.ok else EXIT_MISSING


__all__ = [
    "CATALOG", "DEFAULT_CONTEXT", "DEFAULT_LOCALE", "EXIT_MISSING", "EXIT_OK", "EXIT_SOURCE_ERROR", "EXIT_USAGE",
    "I18nCatalogError", "I18nCheckReport", "I18nError", "I18nFormatError", "I18nLocaleError",
    "I18nRegistrationError", "OPERATOR_CONTEXT", "SUPPORTED_LOCALES", "build_translations_dict", "check_sources",
    "current_locale", "extract_ui_strings", "find_missing_keys", "format_fields", "main", "missing_translations",
    "normalize_locale", "placeholder_mismatches", "register", "tr", "translate", "unregister",
]


if __name__ == "__main__":  # pragma: no cover - execução direta
    sys.exit(main())
