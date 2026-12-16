#!/usr/bin/env python3
"""Auditoria offline de dependências do Catalog Anchor: declaradas, instaladas, licenças e SBOM (item P8-4).

Propósito
    Consolida, sem rede e sem instalar nada:

    - as dependências **declaradas** em ``pyproject.toml`` (runtime e extras, como ``dev``);
    - a **versão e a licença instaladas** de cada uma, lidas dos metadados do ambiente atual
      (``importlib.metadata``), com classificação em permissiva / copyleft / não declarada;
    - o **SBOM CycloneDX** dos artefatos de release (``release/*.zip`` e ``*.whl``), via ``tools/sbom.py``,
      e a tabela de licenças desses componentes;
    - a situação do **pip-audit**: detectado como módulo ou executável quando já existe no ambiente. Por padrão
      ele **não é executado**, porque a consulta de vulnerabilidades exige rede; ``--run-pip-audit`` o chama
      explicitamente, para quem tem rede e quer o resultado.

Limites
    - Sem ``--run-pip-audit``, a auditoria não diz se há vulnerabilidades conhecidas; diz só o que está declarado,
      instalado e empacotado.
    - Dependências não instaladas no ambiente aparecem como ``não instalado`` (não são instaladas aqui).
    - Licença lida dos metadados do pacote instalado; quando ausente, a linha fica ``não declarada``.

Códigos de saída
    0  auditoria concluída sem problemas bloqueantes;
    1  problema bloqueante (SBOM inválido, copyleft em dependência de runtime, ou dependência ausente com ``--strict``);
    2  uso inválido da linha de comando;
    3  falha de E/S.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import importlib.metadata as importlib_metadata
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import ModuleType
from typing import Any, Callable, Mapping, Sequence
import tomllib

TOOL_NAME = "catalog-anchor-dependency-audit"
TOOL_VERSION = "1.0.0"

ROOT = Path(__file__).resolve().parents[1]

EXIT_OK = 0
EXIT_BLOCKING = 1
EXIT_USAGE = 2
EXIT_IO_ERROR = 3

PIP_AUDIT_NAME = "pip-audit"
PIP_AUDIT_TIMEOUT_S = 600.0

#: Licenças cujo uso em distribuição do projeto (MIT) não exige reciprocidade. Comparação por substring, em maiúsculas.
PERMISSIVE_MARKERS = ("MIT", "BSD", "APACHE", "ISC", "PSF", "PYTHON SOFTWARE", "UNLICENSE", "CC0", "ZLIB", "MPL-2.0",
                      "MOZILLA PUBLIC LICENSE")
#: Licenças com reciprocidade (copyleft) ou não comerciais: exigem decisão antes de distribuir junto.
COPYLEFT_MARKERS = ("GPL", "LGPL", "AGPL", "EUPL", "SSPL", "CC-BY-NC", "NON-COMMERCIAL", "NONCOMMERCIAL")

_REQUIREMENT_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*(?P<spec>[^;]*?)\s*(?:;.*)?$"
)

Lookup = Callable[[str], Mapping[str, Any]]
Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


def _load_sibling(name: str) -> ModuleType:
    """Carrega ``tools/<name>.py`` pelo caminho (funciona com ``python -I``)."""
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - ambiente de importação quebrado
        raise ImportError(f"Não foi possível carregar {path.name}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


sbom = _load_sibling("sbom")
cr = sbom.cr


class AuditError(Exception):
    """Falha de leitura da configuração ou de E/S durante a auditoria."""


@dataclass(frozen=True)
class DeclaredDependency:
    """Uma linha de dependência declarada em ``pyproject.toml``."""

    name: str
    specifier: str
    group: str  # "runtime" ou o nome do extra (ex.: "dev")


@dataclass
class DependencyRow:
    """Situação de uma dependência declarada no ambiente atual."""

    name: str
    group: str
    specifier: str
    installed_version: str | None
    license: str
    license_class: str
    status: str  # "instalado" ou "não instalado"


@dataclass
class PipAuditStatus:
    """Estado do pip-audit no ambiente (detectado; executado só sob pedido explícito)."""

    present: bool
    via: str | None
    executed: bool
    exit_code: int | None = None
    summary: str = ""


@dataclass
class AuditReport:
    """Resultado completo da auditoria offline."""

    project_version: str
    dependencies: list[DependencyRow] = field(default_factory=list)
    sbom_status: str = "não gerado"
    sbom_components: int = 0
    license_rows: list[dict[str, Any]] = field(default_factory=list)
    pip_audit: PipAuditStatus = field(default_factory=lambda: PipAuditStatus(False, None, False))
    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serializa o relatório (sem caminhos absolutos da máquina)."""
        return {
            "tool": TOOL_NAME,
            "tool_version": TOOL_VERSION,
            "project_version": self.project_version,
            "dependencies": [asdict(item) for item in self.dependencies],
            "sbom": {"status": self.sbom_status, "components": self.sbom_components},
            "license_table": self.license_rows,
            "pip_audit": asdict(self.pip_audit),
            "blocking": self.blocking,
            "warnings": self.warnings,
        }


def classify_license(text: str) -> str:
    """Classifica uma licença livre como ``permissiva``, ``copyleft``, ``não declarada`` ou ``desconhecida``.

    A checagem de copyleft vem antes: ``GPL`` contém a sequência ``MIT`` apenas por acaso, mas ``LGPL``/``GPL``
    nunca devem virar permissivas.
    """
    value = (text or "").strip().upper()
    if not value or value in {"UNKNOWN", "NOT DECLARED", "NÃO DECLARADA"}:
        return "não declarada"
    if any(marker in value for marker in COPYLEFT_MARKERS):
        return "copyleft"
    if any(marker in value for marker in PERMISSIVE_MARKERS):
        return "permissiva"
    return "desconhecida"


def _load_pyproject(pyproject: Path) -> dict[str, Any]:
    """Lê o TOML do projeto. Raises :class:`AuditError` com mensagem acionável."""
    try:
        return tomllib.loads(Path(pyproject).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AuditError(f"pyproject.toml não encontrado em {Path(pyproject).parent.name or '.'}.") from exc
    except tomllib.TOMLDecodeError as exc:
        raise AuditError(f"pyproject.toml inválido: {exc}.") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise AuditError(f"Falha ao ler pyproject.toml: {exc}.") from exc


def read_project_version(pyproject: Path) -> str:
    """Versão declarada em ``[project].version`` (``"?"`` quando ausente)."""
    return str(_load_pyproject(pyproject).get("project", {}).get("version", "?"))


def read_declared_dependencies(pyproject: Path) -> list[DeclaredDependency]:
    """Lê ``[project].dependencies`` e ``[project.optional-dependencies]`` do ``pyproject.toml``.

    Raises:
        AuditError: Arquivo ausente, ilegível ou TOML inválido.
    """
    project = _load_pyproject(pyproject).get("project", {})
    declared: list[DeclaredDependency] = []
    for line in project.get("dependencies", []) or []:
        declared.append(_parse_requirement_line(line, "runtime"))
    for group, lines in sorted((project.get("optional-dependencies", {}) or {}).items()):
        for line in lines or []:
            declared.append(_parse_requirement_line(line, group))
    return [item for item in declared if item is not None]


def _parse_requirement_line(line: str, group: str) -> DeclaredDependency | None:
    match = _REQUIREMENT_RE.match(str(line))
    if match is None:
        return None
    return DeclaredDependency(match.group("name"), (match.group("spec") or "").strip(), group)


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed_license(metadata: Mapping[str, Any]) -> str:
    """Licença de um pacote instalado: ``License-Expression``, ``License`` ou classificador ``License ::``."""
    expression = str(metadata.get("License-Expression", "") or "").strip()
    if expression:
        return expression
    free = str(metadata.get("License", "") or "").strip()
    if free and free.upper() != "UNKNOWN" and len(free) <= 120 and "\n" not in free:
        return free
    for classifier in metadata.get("Classifier", []) or []:
        if str(classifier).startswith("License ::"):
            return str(classifier).split("::")[-1].strip()
    return ""


def default_lookup(name: str) -> Mapping[str, Any]:
    """Metadados do pacote instalado no ambiente atual (somente leitura). Levanta ``PackageNotFoundError``."""
    metadata = importlib_metadata.metadata(name)
    classifiers = metadata.get_all("Classifier") or []
    version = importlib_metadata.version(name)
    return {
        "Version": version,
        "License-Expression": metadata.get("License-Expression", ""),
        "License": metadata.get("License", ""),
        "Classifier": classifiers,
    }


def build_dependency_rows(
    declared: Sequence[DeclaredDependency],
    lookup: Lookup | None = None,
) -> list[DependencyRow]:
    """Cruza as dependências declaradas com o ambiente instalado (sem instalar nada)."""
    find = lookup or default_lookup
    rows: list[DependencyRow] = []
    for item in declared:
        try:
            metadata = find(item.name)
        except importlib_metadata.PackageNotFoundError:
            rows.append(DependencyRow(item.name, item.group, item.specifier, None, "", "não declarada",
                                      "não instalado"))
            continue
        license_text = installed_license(metadata)
        rows.append(DependencyRow(
            item.name, item.group, item.specifier, str(metadata.get("Version", "")) or None,
            license_text, classify_license(license_text), "instalado",
        ))
    return sorted(rows, key=lambda row: (row.group, _normalize(row.name)))


def detect_pip_audit(
    find_spec: Callable[[str], Any] = importlib.util.find_spec,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[bool, str | None]:
    """Detecta o pip-audit já instalado (módulo ``pip_audit`` ou executável ``pip-audit``). Não instala nada."""
    if find_spec("pip_audit") is not None:
        return True, "módulo"
    if which(PIP_AUDIT_NAME):
        return True, "executável"
    return False, None


def run_pip_audit(
    *,
    via: str | None,
    runner: Runner | None = None,
    timeout_s: float = PIP_AUDIT_TIMEOUT_S,
) -> PipAuditStatus:
    """Executa o pip-audit sobre o ambiente atual, somente quando o usuário pede (consulta serviços remotos).

    O comando é montado como lista (sem shell), sem argumentos que escrevam arquivos. Retorna o código de
    saída e um resumo de uma linha; a saída completa do pip-audit não é guardada.
    """
    command = [sys.executable, "-m", "pip_audit"] if via == "módulo" else [PIP_AUDIT_NAME]
    command += ["--progress-spinner", "off"]
    try:
        completed = (runner or _default_runner)(command, timeout_s)
    except subprocess.TimeoutExpired:
        return PipAuditStatus(True, via, True, None, f"pip-audit excedeu {timeout_s:.0f}s.")
    except OSError as exc:
        return PipAuditStatus(True, via, False, None, f"falha ao executar pip-audit: {exc.strerror or exc}.")
    summary = "sem vulnerabilidades conhecidas" if completed.returncode == 0 else \
        "pip-audit reportou problemas (ver saída do comando)."
    return PipAuditStatus(True, via, True, completed.returncode, summary)


def _default_runner(command: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(command), capture_output=True, text=True, timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")


def sbom_section(artifacts: Sequence[Path]) -> tuple[str, int, list[dict[str, Any]], str | None]:
    """Gera o SBOM dos artefatos e devolve ``(status, componentes, tabela, erro)``.

    Não gera nada quando não há artefatos (``status`` = ``sem artefatos``).
    """
    existing = [Path(item) for item in artifacts if Path(item).is_file()]
    if not existing:
        return "sem artefatos", 0, [], None
    try:
        document = sbom.build_sbom(existing, sbom.SbomOptions(include_files=False, project_root=None))
        rows = sbom.license_table(document)
    except (sbom.SbomError, OSError) as exc:
        return "inválido", 0, [], str(exc)
    return "ok", len(document.get("components", [])), rows, None


def build_report(
    pyproject: Path,
    artifacts: Sequence[Path],
    *,
    lookup: Lookup | None = None,
    find_spec: Callable[[str], Any] = importlib.util.find_spec,
    which: Callable[[str], str | None] = shutil.which,
    run_pip: bool = False,
    runner: Runner | None = None,
    strict: bool = False,
) -> AuditReport:
    """Monta o relatório completo. Não grava nada e não acessa a rede (exceto com ``run_pip``)."""
    report = AuditReport(project_version=read_project_version(Path(pyproject)))
    declared = read_declared_dependencies(Path(pyproject))
    report.dependencies = build_dependency_rows(declared, lookup)
    for row in report.dependencies:
        if row.group == "runtime" and row.license_class == "copyleft":
            report.blocking.append(f"{row.name}: licença copyleft '{row.license}' em dependência de runtime.")
        if row.status != "instalado" and (strict or row.group == "runtime"):
            report.blocking.append(f"{row.name} ({row.group}) não está instalado; instale-o no ambiente de auditoria.")
        elif row.status != "instalado":
            report.warnings.append(f"{row.name} ({row.group}) não instalado: licença não verificada.")
    status, components, rows, error = sbom_section(artifacts)
    report.sbom_status, report.sbom_components, report.license_rows = status, components, rows
    if error:
        report.blocking.append(f"SBOM dos artefatos inválido: {error}")
    present, via = detect_pip_audit(find_spec, which)
    report.pip_audit = PipAuditStatus(present, via, False, None,
                                      "detectado; não executado (use --run-pip-audit com rede)"
                                      if present else "não instalado neste ambiente (nada foi instalado).")
    if run_pip and present:
        report.pip_audit = run_pip_audit(via=via, runner=runner)
        if report.pip_audit.exit_code not in (None, 0):
            report.blocking.append("pip-audit encontrou problemas; ver a saída do comando.")
    return report


def render_markdown(report: AuditReport) -> str:
    """Relatório Markdown: dependências, licenças do SBOM, pip-audit e pendências."""

    def cell(value: Any) -> str:
        return str(value if value not in (None, "") else "—").replace("|", "\\|").replace("\n", " ")

    lines = [
        f"# Auditoria offline de dependências — Catalog Anchor {report.project_version}",
        "",
        f"Gerado por `tools/audit_dependencies.py` ({TOOL_NAME} {TOOL_VERSION}). Sem rede; nada foi instalado.",
        "",
        "## Dependências declaradas",
        "",
        "| Grupo | Pacote | Especificação | Versão instalada | Licença | Classe | Estado |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in report.dependencies:
        lines.append(f"| {cell(row.group)} | {cell(row.name)} | {cell(row.specifier)} | "
                     f"{cell(row.installed_version)} | {cell(row.license)} | {cell(row.license_class)} | "
                     f"{cell(row.status)} |")
    lines += ["", f"## SBOM dos artefatos de release (estado: {report.sbom_status}, "
              f"{report.sbom_components} componente(s))", ""]
    if report.license_rows:
        lines += ["| Componente | Versão | Tipo | Licença | SHA-256 |", "| --- | --- | --- | --- | --- |"]
        for row in report.license_rows:
            digest = f"`{row['sha256'][:16]}…`" if row["sha256"] else "—"
            lines.append(f"| {cell(row['name'])} | {cell(row['version'])} | {cell(row['type'])} | "
                         f"{cell(', '.join(row['licenses']))} | {digest} |")
    else:
        lines.append("Nenhum artefato de release encontrado; gere-o com `tools/pack_extension.py` e "
                     "`tools/build_wheel.py` antes de auditar.")
    lines += ["", "## pip-audit", "", f"- Situação: {report.pip_audit.summary}",
              f"- Detectado: {'sim (' + str(report.pip_audit.via) + ')' if report.pip_audit.present else 'não'}", ""]
    lines += ["## Pendências bloqueantes", ""]
    lines += [f"- {item}" for item in report.blocking] or ["Nenhuma."]
    lines += ["", "## Avisos", ""]
    lines += [f"- {item}" for item in report.warnings] or ["Nenhum."]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser da CLI."""
    parser = argparse.ArgumentParser(
        prog="audit_dependencies.py",
        description="Auditoria offline de dependências: declaradas, instaladas, licenças e SBOM dos artefatos.",
        epilog="Códigos de saída: 0 ok; 1 problema bloqueante; 2 uso inválido; 3 E/S.",
    )
    parser.add_argument("--pyproject", type=Path, default=ROOT / "pyproject.toml")
    parser.add_argument("--artifacts", type=Path, nargs="*", default=None,
                        help="Artefatos .zip/.whl (padrão: release/ do projeto).")
    parser.add_argument("--output", "-o", type=Path, help="Grava o relatório Markdown neste arquivo.")
    parser.add_argument("--json", action="store_true", help="Imprime o relatório em JSON no stdout.")
    parser.add_argument("--strict", action="store_true", help="Trata dependências não instaladas como bloqueantes.")
    parser.add_argument("--run-pip-audit", action="store_true",
                        help="Executa o pip-audit, se estiver instalado (usa rede; não é o padrão).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI (códigos de saída no docstring do módulo)."""
    args = build_parser().parse_args(argv)
    artifacts = args.artifacts if args.artifacts is not None else cr.discover_artifacts([cr.DEFAULT_RELEASE_DIR])
    try:
        report = build_report(args.pyproject, artifacts, run_pip=args.run_pip_audit, strict=args.strict)
    except AuditError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    except OSError as exc:
        print(f"Falha de E/S: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    markdown = render_markdown(report)
    try:
        if args.output:
            cr.atomic_write_text(Path(args.output), markdown)
    except OSError as exc:
        print(f"Falha ao gravar o relatório: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    elif not args.output:
        sys.stdout.write(markdown)
    return EXIT_BLOCKING if report.blocking else EXIT_OK


__all__ = [
    "AuditError", "AuditReport", "DeclaredDependency", "DependencyRow", "PipAuditStatus", "build_dependency_rows",
    "build_parser", "build_report", "classify_license", "detect_pip_audit", "installed_license", "main",
    "read_declared_dependencies", "read_project_version", "render_markdown", "run_pip_audit", "sbom_section",
]


if __name__ == "__main__":
    raise SystemExit(main())
