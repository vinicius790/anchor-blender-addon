#!/usr/bin/env python3
"""Quality gate local do Catalog Anchor: sintaxe, schemas, fixtures, testes, release e ferramentas opcionais.

Propósito
    Executa em sequência as verificações de qualidade do repositório e grava
    ``QUALITY_REPORT.json``. Cada verificação é uma função pura que devolve
    ``(status, detalhe)``, com ``status`` em ``passed``, ``failed``,
    ``skipped``, ``not_run`` (etapa não solicitada ou sem artefato) ou
    ``not_available`` (ferramenta externa ausente neste ambiente); nenhum dos
    dois últimos conta como falha nem como aprovação. Itens P0-7 (verificações no estilo ``blender-dev-tools``: licenças,
    descrições do manifesto, imports/definições duplicados, mypy e spelling
    opcionais), P5-1 (índice do repositório de extensões), P5-2 (SBOM) e P5-6
    (auditoria ``check_release``) estão integrados aqui.

Blender (P1-3)
    O executável é localizado por ``tools/blender_extension.locate_blender``: ``--blender``, depois
    ``BLENDER_EXE``, ``PATH`` e instalações padrão (Steam, Blender Foundation). Quando encontrado, o gate
    executa de fato a CLI oficial (``extension validate/build``), as suítes ``tests/blender/*.py`` e a
    conferência da matriz de versões (``blender_version_matrix``); a origem do binário vai em ``blender_location``.
    ``--with-blender`` torna a ausência do Blender uma falha (``failed``) em vez de ``not_available``; ``--skip-blender``
    desliga a etapa. ``engine_golden_import`` (Godot/Unity/Unreal) fica ``not_available`` sem engine configurada.

Limites
    ``pytest``, ``mypy``, ``codespell``, Blender e o Khronos Validator só
    rodam quando instalados (senão ``not_available``). Sem ``jsonschema`` os schemas
    são conferidos pelo validador stdlib do projeto (subconjunto de Draft 2020-12;
    o detalhe do relatório informa qual validador foi usado). As verificações de
    release/SBOM/repositório ficam ``not_run`` enquanto não houver ``.zip``/``.whl``
    no diretório de release. A compilação de sintaxe é feita em memória: o gate nunca
    grava ``__pycache__``. ``--test-command`` troca o comando da suíte host (por
    exemplo, um runner compatível com pytest) e o relatório registra o comando usado.

Códigos de saída
    0  nenhuma verificação falhou (``not_run``, ``not_available`` e ``skipped`` não reprovam);
    1  ao menos uma verificação falhou.
"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tempfile
from types import ModuleType
from typing import Any, Callable, Iterable, Mapping, Sequence
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from catalog_anchor.core.paths import find_executable  # noqa: E402

STATUS_PASSED = "passed"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
STATUS_NOT_RUN = "not_run"
STATUS_NOT_AVAILABLE = "not_available"
#: Estados que significam "não verificado": mantêm o relatório em ``passed_with_external_checks_pending``.
PENDING_STATUSES = frozenset({STATUS_NOT_RUN, STATUS_NOT_AVAILABLE})
CheckResult = tuple[str, str]

COMPILE_TARGETS = ("catalog_anchor", "tools", "host-tests", "examples", "tests")
MANIFEST_RELATIVE = Path("catalog_anchor/blender_manifest.toml")
SUBPROCESS_TIMEOUT_S = 300
TESTS_TIMEOUT_S = 1800
DETAIL_TAIL_CHARS = 4000
SOURCE_PATTERNS = ("catalog_anchor", "tools")
EXPECTED_RESEARCH_OCCURRENCES = 74
EXPECTED_RESEARCH_UNIQUE = 40


def load_tool(name: str) -> ModuleType:
    """Carrega ``tools/<name>.py`` pelo caminho, reutilizando o módulo já importado."""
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


def _record(checks: list[dict[str, str]], name: str, status: str, detail: str = "") -> None:
    checks.append({"name": name, "status": status, "detail": detail})


def _run(command: Sequence[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    """Executa um comando sem shell, com timeout e saída capturada."""
    return subprocess.run(list(command), cwd=cwd, text=True, capture_output=True, check=False, timeout=timeout)


def _tail(completed: subprocess.CompletedProcess[str]) -> str:
    return (completed.stdout + "\n" + completed.stderr).strip()[-DETAIL_TAIL_CHARS:]


# =============================================================================
# Verificações existentes (sintaxe, schema, pesquisa, benchmark, versões, testes)
# =============================================================================


def check_python_syntax(root: Path = ROOT, targets: Iterable[str] = COMPILE_TARGETS) -> CheckResult:
    """Compila todos os ``.py`` em memória (sem gravar ``__pycache__``)."""
    failures: list[str] = []
    count = 0
    for target in targets:
        base = root / target
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            count += 1
            try:
                compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
            except (SyntaxError, ValueError, OSError) as exc:
                failures.append(f"{path.relative_to(root).as_posix()}: {type(exc).__name__}: {exc}")
    if failures:
        return STATUS_FAILED, "\n".join(failures[:20])
    return STATUS_PASSED, f"{count} arquivo(s) Python compilados em memória."


def _schema_validator() -> tuple[Callable[[Any, Any], None], str]:
    """``(validar, descrição)``: ``jsonschema`` quando instalado; senão o validador stdlib do projeto."""
    try:
        import jsonschema
    except ModuleNotFoundError:
        from catalog_anchor.integrations import validate_json_schema

        def validate(instance: Any, schema: Any) -> None:
            violations = validate_json_schema(instance, schema)
            if violations:
                raise ValueError("; ".join(str(item) for item in violations[:5]))

        return validate, "validador stdlib do projeto (jsonschema não instalado)"

    def validate_full(instance: Any, schema: Any) -> None:
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.validate(instance, schema)

    return validate_full, f"jsonschema {getattr(jsonschema, '__version__', 'n/d')}"


def check_manifest_schema(root: Path = ROOT) -> CheckResult:
    """Valida schemas v3/v3.1/config, migrações v1→v3→v3.1, exemplos/fixtures e os presets embutidos."""
    validate, validator_name = _schema_validator()
    from catalog_anchor.core.migrations import migrate_manifest_to_latest, migrate_manifest_v3_to_v31

    def load(relative: str) -> Any:
        return json.loads((root / relative).read_text(encoding="utf-8"))

    schema_v3 = load("catalog_anchor/schemas/catalog-anchor-manifest-v3.schema.json")
    schema_v31 = load("catalog_anchor/schemas/catalog-anchor-manifest-v3.1.schema.json")
    schema_config = load("catalog_anchor/schemas/catalog-anchor-config-v1.schema.json")
    validate(migrate_manifest_to_latest(load("examples/expected_manifest_godot.json")), schema_v3)
    validate(load("examples/expected_manifest_godot_v3.json"), schema_v3)
    validate(migrate_manifest_v3_to_v31(load("fixtures/manifest_v3_crate.json")), schema_v31)
    validate(load("fixtures/manifest_v31_crate_expected.json"), schema_v31)
    presets = sorted((root / "catalog_anchor/presets").glob("*.json"))
    for preset in presets:
        validate(json.loads(preset.read_text(encoding="utf-8")), schema_config)
    return STATUS_PASSED, (
        f"Migração v1→v3 e v3→v3.1 validada; exemplos/fixtures v3 e v3.1 e {len(presets)} preset(s) conferidos "
        f"contra os schemas; validador: {validator_name}."
    )


def check_research_catalog(root: Path = ROOT) -> CheckResult:
    """Confere a integridade do catálogo de pesquisa (74 ocorrências, 40 pares únicos)."""
    catalog = json.loads((root / "research/references.json").read_text(encoding="utf-8"))
    occurrences = json.loads((root / "research/source_occurrences.json").read_text(encoding="utf-8"))
    source_archive = root / "research/source_archive/Blender.rar"
    if not source_archive.is_file() or source_archive.stat().st_size <= 0:
        raise ValueError("RAR original não foi preservado no repositório.")
    records = catalog.get("records", [])
    ids = [record.get("id") for record in records]
    if catalog.get("source_occurrence_count") != EXPECTED_RESEARCH_OCCURRENCES \
            or len(occurrences.get("records", [])) != EXPECTED_RESEARCH_OCCURRENCES:
        raise ValueError(f"O catálogo não preserva as {EXPECTED_RESEARCH_OCCURRENCES} ocorrências originais.")
    if catalog.get("unique_title_url_count") != EXPECTED_RESEARCH_UNIQUE or len(records) != EXPECTED_RESEARCH_UNIQUE \
            or len(set(ids)) != EXPECTED_RESEARCH_UNIQUE:
        raise ValueError(f"O catálogo deve conter {EXPECTED_RESEARCH_UNIQUE} pares únicos com IDs únicos.")
    unverified = [record for record in records if record.get("metadata_status") == "unverified"]
    if any(record.get("authors") is not None or record.get("year") is not None for record in unverified):
        raise ValueError("Metadados de registros não verificados foram preenchidos sem evidência.")
    return STATUS_PASSED, (f"{EXPECTED_RESEARCH_OCCURRENCES} ocorrências preservadas; {EXPECTED_RESEARCH_UNIQUE} pares únicos; "
                           "metadados não verificados permanecem desconhecidos; RAR original presente.")


def check_benchmark_smoke(root: Path = ROOT) -> CheckResult:
    """Executa o benchmark sintético mínimo de ``tools/benchmark_core.py``."""
    with tempfile.TemporaryDirectory(prefix="catalog-anchor-benchmark-") as tmp:
        output = Path(tmp) / "benchmark.json"
        completed = _run([sys.executable, "-B", str(root / "tools/benchmark_core.py"), "--objects", "10", "--runs", "1",
                          "--warmup", "0", "--output", str(output)], root, SUBPROCESS_TIMEOUT_S)
        if completed.returncode != 0:
            raise RuntimeError(_tail(completed)[-2000:])
        benchmark = json.loads(output.read_text(encoding="utf-8"))
        if benchmark.get("schema") != "catalog-anchor.host-benchmark/v1" or benchmark["scenarios"][0]["object_count"] != 10:
            raise ValueError("O resultado do benchmark não corresponde ao contrato esperado.")
    return STATUS_PASSED, "Benchmark sintético de 10 objetos executado; não mede Blender, engines ou energia."


#: ``(arquivo, regex com 1 grupo = versão, descrição)`` de versões gravadas no código.
HARDCODED_VERSION_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("catalog_anchor/core/manifest.py", r'addon_version: str = "(\d+\.\d+\.\d+)"', "addon_version padrão do manifesto"),
    ("catalog_anchor/application/export_service.py", r'addon_version: str = "(\d+\.\d+\.\d+)"', "addon_version padrão da exportação"),
    ("catalog_anchor/ui/panel.py", r"Catalog Anchor (\d+\.\d+\.\d+) ·", "rótulo do painel"),
    ("catalog_anchor/i18n.py", r'_en\("Catalog Anchor (\d+\.\d+\.\d+) ·', "chave i18n do rodapé do painel"),
    ("tools/benchmark_core.py", r'addon_version="(\d+\.\d+\.\d+)"', "addon_version do benchmark"),
    ("tools/benchmark_core.py", r'"project_version": "(\d+\.\d+\.\d+)"', "project_version do benchmark"),
    ("tools/package_project.py", r"Catalog-Anchor-(\d+\.\d+\.\d+)", "nome padrão do pacote do projeto"),
    ("examples/blender/create_demo_scene.py", r"Catalog Anchor (\d+\.\d+\.\d+)\.", "texto da cena de demonstração"),
    ("README.md", r"\*\*Versão: (\d+\.\d+\.\d+)\*\*", "cabeçalho do README"),
    *((name, r"(?m)^# .*Catalog Anchor (\d+\.\d+\.\d+)", "título do documento") for name in (
        "LIMITATIONS.md", "release/README.md", "docs/SPEC.md", "docs/ARQUITETURA.md", "docs/GUIA_DE_USO.md",
        "docs/IMPLEMENTATION_STATUS.md", "docs/INSTALACAO.md",
    )),
)
RELEASE_NAME_RE = re.compile(r"^catalog_anchor(?:_blender)?-(\d+\.\d+\.\d+)-")


def check_version_consistency(root: Path = ROOT) -> CheckResult:
    """Garante a mesma versão em manifesto, ``pyproject.toml``, ``bl_info``, CHANGELOG, código e artefatos de release."""
    manifest = tomllib.loads((root / MANIFEST_RELATIVE).read_text(encoding="utf-8"))
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version, package_version = manifest["version"], pyproject["project"]["version"]
    if version != package_version:
        raise ValueError(f"Versões divergentes: manifest={version}, pyproject={package_version}")
    init_source = (root / "catalog_anchor/__init__.py").read_text(encoding="utf-8")
    match = re.search(r'"version"\s*:\s*\((\d+),\s*(\d+),\s*(\d+)\)', init_source)
    if not match:
        raise ValueError("bl_info.version não foi encontrada em catalog_anchor/__init__.py")
    bl_info_version = ".".join(match.groups())
    if bl_info_version != version:
        raise ValueError(f"Versão divergente no bl_info: {bl_info_version} != {version}")
    problems: list[str] = []
    changelog = root / "CHANGELOG.md"
    if changelog.is_file():
        released = re.search(r"^##\s+(\d+\.\d+\.\d+)\b", changelog.read_text(encoding="utf-8"), re.MULTILINE)
        if released is None or released.group(1) != version:
            problems.append(f"CHANGELOG.md: primeira versão numerada é {released.group(1) if released else 'ausente'}, esperado {version}")
    for relative, pattern, label in HARDCODED_VERSION_PATTERNS:
        path = root / relative
        if not path.is_file():
            continue
        found = re.findall(pattern, path.read_text(encoding="utf-8"))
        wrong = sorted({item for item in found if item != version})
        if wrong:
            problems.append(f"{relative}: {label} = {', '.join(wrong)} (esperado {version})")
    release_dir = root / "release"
    for artifact in sorted(release_dir.glob("*")) if release_dir.is_dir() else ():
        named = RELEASE_NAME_RE.match(artifact.name)
        if named and named.group(1) != version:
            problems.append(f"release/{artifact.name}: versão {named.group(1)} (esperado {version})")
    if problems:
        raise ValueError("; ".join(problems))
    return STATUS_PASSED, (
        f"manifest={version}; pyproject={package_version}; bl_info={bl_info_version}; CHANGELOG, "
        "versões gravadas no código e nomes dos artefatos de release coerentes"
    )


def check_host_tests(root: Path = ROOT, command: Sequence[str] | None = None) -> CheckResult:
    """Roda a suíte de host (pytest ou ``command`` informado) e resume o resultado.

    Sem ``command`` e sem ``pytest`` instalado devolve ``not_available`` (nunca ``failed``).
    """
    if command is None:
        if importlib.util.find_spec("pytest") is None:
            return STATUS_NOT_AVAILABLE, "pytest não instalado (extra 'dev'); suíte host não executada pelo gate."
        command = [sys.executable, "-B", "-m", "pytest", "-q", "-o", "addopts="]
        runner = "pytest"
    else:
        runner = "comando personalizado: " + " ".join(str(item) for item in command)
    completed = _run(list(command), root, TESTS_TIMEOUT_S)
    detail = (completed.stdout + "\n" + completed.stderr).strip()
    summary = re.search(r"(\d+\s+passed(?:,\s+\d+\s+skipped)?(?:,\s+\d+\s+xfailed)?)(?:\s+in\s+([0-9.]+s))?", detail)
    counts = re.search(r"RESULT passed=(\d+) failed=(\d+) skipped=(\d+)", detail)
    if summary:
        detail = f"Testes de host ({runner}): {summary.group(1)}; duração={summary.group(2) or 'n/d'}\n{detail[-1500:]}"
    elif counts:
        detail = (f"Testes de host ({runner}): {counts.group(1)} passed, {counts.group(2)} failed, "
                  f"{counts.group(3)} skipped\n{detail[-1500:]}")
    return (STATUS_PASSED if completed.returncode == 0 else STATUS_FAILED), detail[-DETAIL_TAIL_CHARS:]


# =============================================================================
# P0-7: verificações no estilo blender-dev-tools (stdlib)
# =============================================================================


def check_manifest_descriptions(root: Path = ROOT) -> CheckResult:
    """Valida o ``blender_manifest.toml`` do projeto com as regras de ``check_release`` (descrições, id, tags, licença)."""
    cr = load_tool("check_release")
    manifest = cr.parse_manifest_bytes((root / MANIFEST_RELATIVE).read_bytes(), member=MANIFEST_RELATIVE.name)
    issues = cr.validate_extension_manifest(manifest, member=MANIFEST_RELATIVE.name)
    errors = [issue for issue in issues if issue.severity is cr.Severity.ERROR]
    if errors:
        return STATUS_FAILED, "; ".join(f"{issue.code}: {issue.message}" for issue in errors)
    warnings = [issue for issue in issues if issue.severity is cr.Severity.WARNING]
    suffix = f" ({len(warnings)} aviso(s): {', '.join(sorted({issue.code for issue in warnings}))})" if warnings else ""
    return STATUS_PASSED, f"Manifesto válido: id={manifest.get('id')}; tagline={len(str(manifest.get('tagline', '')))} caracteres{suffix}."


def check_license_consistency(root: Path = ROOT) -> CheckResult:
    """Confere a coerência da licença entre ``LICENSE``, ``pyproject.toml`` e o manifesto da extensão."""
    cr = load_tool("check_release")
    license_path = next((root / name for name in cr.LICENSE_FILE_PREFIXES if (root / name).is_file()), None)
    if license_path is None:
        return STATUS_FAILED, "Arquivo LICENSE ausente na raiz do projeto."
    detected = cr.detect_license_text(license_path.read_text(encoding="utf-8", errors="replace"))
    if detected is None:
        return STATUS_FAILED, f"Texto de {license_path.name} não reconhecido; use um texto SPDX padrão."
    manifest = tomllib.loads((root / MANIFEST_RELATIVE).read_text(encoding="utf-8"))
    manifest_families = {cr.license_family(item) for item in cr.manifest_declared_licenses(manifest)}
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get("project", {})
    declared = pyproject.get("license")
    text = declared.get("text") if isinstance(declared, dict) else declared
    pyproject_family = cr.license_family(cr.FREE_TEXT_LICENSE_ALIASES.get(str(text).lower(), str(text))) if text else None
    problems: list[str] = []
    if manifest_families != {detected}:
        problems.append(f"manifesto declara {sorted(manifest_families) or 'nada'}, LICENSE é {detected}")
    if pyproject_family != detected:
        problems.append(f"pyproject declara {pyproject_family or 'nada'}, LICENSE é {detected}")
    if problems:
        return STATUS_FAILED, "Licenças divergentes: " + "; ".join(problems)
    return STATUS_PASSED, f"Licença {detected} coerente entre LICENSE, pyproject.toml e blender_manifest.toml."


def _duplicate_imports(tree: ast.Module) -> list[tuple[int, str]]:
    """Imports repetidos no mesmo escopo de módulo (equivalente Python do check de headers duplicados)."""
    seen: dict[str, int] = {}
    found: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            keys = [f"import {alias.name} as {alias.asname}" for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            keys = [f"from {'.' * node.level}{node.module or ''} import {alias.name} as {alias.asname}" for alias in node.names]
        else:
            continue
        for key in keys:
            if key in seen:
                found.append((node.lineno, key.replace(" as None", "")))
            seen[key] = node.lineno
    return found


def _duplicate_definitions(tree: ast.Module) -> list[tuple[int, str]]:
    """Funções/classes de módulo definidas duas vezes sem decorador (a primeira definição fica inalcançável)."""
    seen: dict[str, int] = {}
    found: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.decorator_list:
            if node.name in seen:
                found.append((node.lineno, node.name))
            seen[node.name] = node.lineno
    return found


def check_duplicate_declarations(root: Path = ROOT, patterns: Iterable[str] = SOURCE_PATTERNS) -> CheckResult:
    """Detecta imports e definições duplicados no nível de módulo em ``catalog_anchor/`` e ``tools/``."""
    problems: list[str] = []
    count = 0
    for target in patterns:
        base = root / target
        for path in sorted(base.rglob("*.py")) if base.exists() else ():
            if "__pycache__" in path.parts:
                continue
            count += 1
            try:
                tree = ast.parse(path.read_bytes(), filename=str(path))
            except (SyntaxError, ValueError):
                continue  # erro de sintaxe é reportado por python_compileall
            relative = path.relative_to(root).as_posix()
            problems += [f"{relative}:{line}: import duplicado ({text})" for line, text in _duplicate_imports(tree)]
            problems += [f"{relative}:{line}: definição duplicada de '{text}'" for line, text in _duplicate_definitions(tree)]
    if problems:
        return STATUS_FAILED, "\n".join(problems[:30])
    return STATUS_PASSED, f"{count} arquivo(s) sem imports ou definições duplicados."


def check_optional_tool(name: str, arguments: Sequence[str], root: Path = ROOT, *, timeout: float = SUBPROCESS_TIMEOUT_S) -> CheckResult:
    """Executa uma ferramenta externa opcional (``mypy``/``codespell``); ``not_available`` se não estiver instalada."""
    executable = find_executable(name)
    if executable is None:
        return STATUS_NOT_AVAILABLE, f"{name} não instalado; verificação opcional não executada."
    try:
        completed = _run([executable, *arguments], root, timeout)
    except subprocess.TimeoutExpired:
        return STATUS_FAILED, f"{name} excedeu {timeout:.0f}s."
    except OSError as exc:
        return STATUS_FAILED, f"{name} não pôde ser executado: {exc.strerror or exc}"
    return (STATUS_PASSED if completed.returncode == 0 else STATUS_FAILED), _tail(completed) or f"{name} sem saída."


# =============================================================================
# P5-1 / P5-2 / P5-6: release, SBOM e repositório de extensões
# =============================================================================


def _release_artifacts(release_dir: Path) -> list[Path]:
    cr = load_tool("check_release")
    return cr.discover_artifacts([release_dir]) if release_dir.is_dir() else []


def check_release_audit(release_dir: Path, root: Path = ROOT) -> CheckResult:
    """Audita os artefatos de ``release_dir`` com ``check_release`` (``not_run`` sem artefatos)."""
    cr = load_tool("check_release")
    artifacts = _release_artifacts(release_dir)
    if not artifacts:
        return STATUS_NOT_RUN, f"Nenhum .zip/.whl em {release_dir.name}/; gere os artefatos para auditar."
    options = cr.AuditOptions(expected_version=cr.read_project_version(root))
    report = cr.audit_release(artifacts, options, checksum_file=cr.find_checksum_file([release_dir]), display_root=root)
    payload = report.to_dict()
    summary = payload["summary"]
    if report.status == "failed":
        codes = sorted({issue.code for issue in report.all_issues if issue.severity is cr.Severity.ERROR})
        return STATUS_FAILED, f"{summary['errors']} erro(s) em {summary['artifacts']} artefato(s): {', '.join(codes)}"
    return STATUS_PASSED, f"{summary['artifacts']} artefato(s) auditados; {summary['warnings']} aviso(s)."


def _digest_map(items: Iterable[tuple[str, bytes]]) -> dict[str, str]:
    import hashlib

    return {name: hashlib.sha256(data).hexdigest() for name, data in items}


def check_release_freshness(release_dir: Path, root: Path = ROOT) -> CheckResult:
    """Confere se o ZIP/wheel de ``release_dir`` corresponde ao conteúdo atual de ``catalog_anchor/``.

    Um artefato defasado (arquivos novos ausentes, conteúdo diferente ou arquivos removidos que ainda
    constam) reprova: o release distribuiria código que não é o do repositório. ``not_run`` sem artefatos.
    """
    import zipfile

    pack = load_tool("pack_extension")
    addon = root / "catalog_anchor"
    expected = _digest_map((path.relative_to(addon).as_posix(), path.read_bytes()) for path in pack.iter_package_files(addon))
    archives = sorted(release_dir.glob("*.zip")) + sorted(release_dir.glob("*.whl")) if release_dir.is_dir() else []
    if not archives:
        return STATUS_NOT_RUN, f"Nenhum .zip/.whl em {release_dir.name}/; frescor não verificado."
    problems: list[str] = []
    for archive in archives:
        with zipfile.ZipFile(archive) as package:
            if archive.suffix == ".zip":
                actual = _digest_map((info.filename, package.read(info)) for info in package.infolist() if not info.is_dir())
            else:
                actual = _digest_map((info.filename.split("/", 1)[1], package.read(info)) for info in package.infolist()
                                     if not info.is_dir() and info.filename.startswith("catalog_anchor/"))
        stale = sorted(name for name in actual.keys() & expected.keys() if actual[name] != expected[name])
        missing = sorted(expected.keys() - actual.keys())
        extra = sorted(actual.keys() - expected.keys())
        if stale or missing or extra:
            problems.append(f"{archive.name}: {len(stale)} alterado(s), {len(missing)} ausente(s), {len(extra)} a mais "
                            f"(ex.: {', '.join((stale + missing + extra)[:5])})")
    if problems:
        return STATUS_FAILED, "Artefato(s) defasado(s); regenere com tools/pack_extension.py e tools/build_wheel.py: " + "; ".join(problems)
    return STATUS_PASSED, f"{len(archives)} artefato(s) idênticos ao conteúdo atual de catalog_anchor/ ({len(expected)} arquivos)."


def check_sbom(release_dir: Path, root: Path = ROOT) -> CheckResult:
    """Gera e valida o SBOM CycloneDX 1.5 dos artefatos (``not_run`` sem artefatos)."""
    sbom = load_tool("sbom")
    artifacts = _release_artifacts(release_dir)
    if not artifacts:
        return STATUS_NOT_RUN, f"Nenhum .zip/.whl em {release_dir.name}/; SBOM não gerado."
    document = sbom.build_sbom(artifacts, sbom.SbomOptions(project_root=root))
    problems = sbom.validate_sbom(document)
    if problems:
        return STATUS_FAILED, "; ".join(problems[:5])
    return STATUS_PASSED, f"CycloneDX {document['specVersion']} válido: {len(document['components'])} componente(s); {document['serialNumber']}"


def check_extension_repository(release_dir: Path) -> CheckResult:
    """Constrói o repositório de extensões em diretório temporário e o verifica (``not_run`` sem ``.zip``)."""
    repo = load_tool("build_extension_repo")
    archives = repo.collect_archives([release_dir]) if release_dir.is_dir() else []
    if not archives:
        return STATUS_NOT_RUN, f"Nenhuma extensão .zip em {release_dir.name}/; repositório não gerado."
    build = repo.build_repository(archives)
    if not build.ok:
        return STATUS_FAILED, "; ".join(f"{issue.code}: {issue.message}" for issue in build.errors)[:DETAIL_TAIL_CHARS]
    with tempfile.TemporaryDirectory(prefix="catalog-anchor-repo-") as tmp:
        repo.write_repository(build, Path(tmp))
        verification = repo.verify_repository(Path(tmp))
    errors = [issue for issue in verification if issue.severity.value == "error"]
    if errors:
        return STATUS_FAILED, "; ".join(f"{issue.code}: {issue.message}" for issue in errors)[:DETAIL_TAIL_CHARS]
    return STATUS_PASSED, f"index.json v1 com {len(build.entries)} extensão(ões) gerado e verificado."


# =============================================================================
# P1-1 / P1-2 / P1-6: matriz de versões do Blender e import golden das engines
# =============================================================================

BLENDER_MATRIX_WORKFLOW = Path(".github/workflows/blender.yml")
_MATRIX_VERSION_RE = re.compile(r"""blender:\s*["']?(\d+\.\d+(?:\.\d+)?)["']?""")
#: Variáveis que apontam para uma engine instalada. Sem elas o import golden automático não tem como rodar.
ENGINE_BINARY_VARIABLES: dict[str, str] = {"godot": "GODOT_BIN", "unity": "UNITY_EDITOR", "unreal": "UNREAL_EDITOR_CMD"}
ENGINE_CHECKLIST_DIR = "tests/blender/checklists"


def check_blender_matrix(root: Path = ROOT) -> CheckResult:
    """Confere que o CI declara a matriz (LTS 4.2 e 4.5 e a série 5.x) e que ``blender_version_min`` está nela.

    A leitura é textual (sem PyYAML): cada versão da matriz aparece como ``blender: "X.Y.Z"`` no workflow.
    """
    manifest = tomllib.loads((root / MANIFEST_RELATIVE).read_text(encoding="utf-8"))
    minimum = str(manifest.get("blender_version_min", ""))
    workflow = root / BLENDER_MATRIX_WORKFLOW
    if not workflow.is_file():
        raise ValueError(f"Workflow da matriz ausente: {BLENDER_MATRIX_WORKFLOW.as_posix()}")
    versions = list(dict.fromkeys(_MATRIX_VERSION_RE.findall(workflow.read_text(encoding="utf-8"))))
    if not versions:
        raise ValueError(f"{BLENDER_MATRIX_WORKFLOW.as_posix()} não declara nenhuma versão de Blender na matriz.")
    problems: list[str] = []
    if minimum not in versions:
        problems.append(f"blender_version_min={minimum} não está na matriz ({', '.join(versions)})")
    if not any(item.startswith("4.2.") for item in versions):
        problems.append("falta a linha LTS 4.2")
    if not any(item.startswith("4.5.") for item in versions):
        problems.append("falta a linha LTS 4.5")
    if not any(item.startswith("5.") for item in versions):
        problems.append("falta a série 5.x")
    if problems:
        raise ValueError("Matriz de versões incoerente: " + "; ".join(problems))
    return STATUS_PASSED, f"Matriz do CI: {', '.join(versions)}; blender_version_min={minimum} coberto."


def check_engine_golden_import(environ: Mapping[str, str] | None = None) -> CheckResult:
    """Import golden Godot/Unity/Unreal (P1-6): ``not_available`` sem engine configurada; com engine, ``not_run`` até haver projeto mínimo.

    Sem engine o gate não finge aprovação: o procedimento manual fica versionado em ``tests/blender/checklists/``.
    """
    env = os.environ if environ is None else environ
    configured = [engine for engine, variable in ENGINE_BINARY_VARIABLES.items() if env.get(variable, "").strip()]
    if not configured:
        return STATUS_NOT_AVAILABLE, (
            "Godot/Unity/Unreal não configurados (GODOT_BIN, UNITY_EDITOR, UNREAL_EDITOR_CMD); "
            f"procedimento manual em {ENGINE_CHECKLIST_DIR}/<engine>.md."
        )
    return STATUS_NOT_RUN, (
        f"Engine(s) configurada(s): {', '.join(configured)}; o projeto mínimo headless ainda não é automatizado. "
        f"Siga {ENGINE_CHECKLIST_DIR}/<engine>.md e registre o resultado."
    )


# =============================================================================
# Orquestração
# =============================================================================


def _guarded(checks: list[dict[str, str]], name: str, runner: Callable[[], CheckResult]) -> None:
    """Executa ``runner`` registrando falhas inesperadas (nunca silenciosas) como ``failed``."""
    try:
        status, detail = runner()
    except subprocess.TimeoutExpired as exc:
        _record(checks, name, STATUS_FAILED, f"Timeout após {exc.timeout:.0f}s.")
    except Exception as exc:  # noqa: BLE001 - o gate precisa registrar qualquer falha como resultado
        _record(checks, name, STATUS_FAILED, f"{type(exc).__name__}: {exc}")
    else:
        _record(checks, name, status, detail)


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser da CLI."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--test-command", default=None,
                        help="Comando da suíte host (padrão: python -m pytest). Use um runner compatível quando o pytest "
                             "não estiver instalado; o relatório registra o comando.")
    parser.add_argument("--with-blender", action="store_true",
                        help="Exige o Blender: se não for localizado, as etapas Blender falham (em vez de not_available).")
    parser.add_argument("--skip-blender", action="store_true", help="Não executa nenhuma etapa Blender (not_run).")
    parser.add_argument("--blender", default=None,
                        help="Executável do Blender. Sem esta opção: BLENDER_EXE, depois PATH e instalações padrão "
                             "(Steam, Blender Foundation).")
    parser.add_argument("--release-dir", type=Path, default=ROOT / "release",
                        help="Diretório com .zip/.whl para auditoria, SBOM e repositório (padrão: release/).")
    parser.add_argument("--output", type=Path, default=ROOT / "QUALITY_REPORT.json")
    return parser


def run_checks(args: argparse.Namespace) -> list[dict[str, str]]:
    """Executa todas as verificações e devolve a lista de resultados."""
    checks: list[dict[str, str]] = []
    release_dir = Path(args.release_dir).expanduser()
    _guarded(checks, "python_compileall", check_python_syntax)
    _guarded(checks, "manifest_schema_and_migration", check_manifest_schema)
    _guarded(checks, "research_catalog_integrity", check_research_catalog)
    _guarded(checks, "host_benchmark_smoke", check_benchmark_smoke)
    _guarded(checks, "version_metadata_consistency", check_version_consistency)
    _guarded(checks, "manifest_descriptions", check_manifest_descriptions)
    _guarded(checks, "license_consistency", check_license_consistency)
    _guarded(checks, "duplicate_declarations", check_duplicate_declarations)
    _guarded(checks, "release_freshness", lambda: check_release_freshness(release_dir))
    _guarded(checks, "release_audit", lambda: check_release_audit(release_dir))
    _guarded(checks, "sbom_cyclonedx", lambda: check_sbom(release_dir))
    _guarded(checks, "extension_repository_index", lambda: check_extension_repository(release_dir))
    if args.skip_tests:
        _record(checks, "host_tests", STATUS_SKIPPED)
    else:
        test_command = shlex.split(args.test_command, posix=os.name != "nt") if getattr(args, "test_command", None) else None
        _guarded(checks, "host_tests", lambda: check_host_tests(command=test_command))
    _blender_stage(checks, args)
    _guarded(checks, "blender_version_matrix", check_blender_matrix)
    _guarded(checks, "engine_golden_import", check_engine_golden_import)
    gltf_validator = find_executable(os.environ.get("GLTF_VALIDATOR_BIN", "gltf_validator"))
    _record(checks, "khronos_gltf_validator", "available" if gltf_validator else STATUS_NOT_AVAILABLE,
            gltf_validator or "Ferramenta externa não instalada.")
    _guarded(checks, "mypy_optional", lambda: check_optional_tool("mypy", ["--ignore-missing-imports", "--no-error-summary", "catalog_anchor"]))
    _guarded(checks, "spelling_optional", lambda: check_optional_tool("codespell", ["--quiet-level", "2", "catalog_anchor", "tools", "docs"]))
    return checks


#: Etapas que dependem de um Blender real (CLI oficial e as suítes ``tests/blender``), na ordem de execução.
BLENDER_STAGE_CHECKS: tuple[str, ...] = (
    "blender_location", "blender_extension_cli", "blender_integration_suite", "blender_features_suite",
    "blender_interchange_suite", "blender_export_options_suite", "blender_lod_material_suite",
)


def _blender_stage(checks: list[dict[str, str]], args: argparse.Namespace) -> None:
    """Localiza o Blender e executa as etapas Blender, ou registra por que não foram executadas.

    Sem Blender encontrado: ``not_available`` (ou ``failed`` com ``--with-blender``). Com ``--skip-blender``: ``not_run``.
    Um ``--blender`` explícito que não existe conta como "não encontrado", nunca como uma busca silenciosa em outro lugar.
    """
    if getattr(args, "skip_blender", False):
        for name in BLENDER_STAGE_CHECKS:
            _record(checks, name, STATUS_NOT_RUN, "--skip-blender: etapa Blender desligada nesta execução.")
        return
    required = bool(getattr(args, "with_blender", False))
    explicit = getattr(args, "blender", None)
    try:
        location = load_tool("blender_extension").locate_blender(explicit)
    except OSError as exc:  # BlenderNotFoundError é um FileNotFoundError
        status = STATUS_FAILED if required else STATUS_NOT_AVAILABLE
        for name in BLENDER_STAGE_CHECKS:
            _record(checks, name, status, f"{exc} Etapa não executada.")
        return
    _record(checks, "blender_location", STATUS_PASSED, f"{location.path} (origem: {location.source})")
    _guarded(checks, "blender_extension_cli", lambda: _blender_cli(location.path))
    _guarded(checks, "blender_integration_suite", lambda: _blender_suite(location.path))
    _guarded(checks, "blender_features_suite", lambda: _blender_suite(location.path, FEATURES_SUITE, BLENDER_FEATURES_MARKER))
    _guarded(checks, "blender_interchange_suite",
             lambda: _blender_suite(location.path, INTERCHANGE_SUITE, BLENDER_INTERCHANGE_MARKER))
    _guarded(checks, "blender_export_options_suite",
             lambda: _blender_suite(location.path, EXPORT_OPTIONS_SUITE, BLENDER_EXPORT_OPTIONS_MARKER))
    _guarded(checks, "blender_lod_material_suite",
             lambda: _blender_suite(location.path, LOD_MATERIAL_SUITE, BLENDER_LOD_MATERIAL_MARKER))


def _blender_cli(blender: str) -> CheckResult:
    """``extension validate`` + ``extension build`` oficiais; o ZIP sai em diretório temporário (não polui ``dist/``)."""
    with tempfile.TemporaryDirectory(prefix="catalog-anchor-official-") as tmp:
        completed = _run([sys.executable, "-B", str(ROOT / "tools/blender_extension.py"), "all", "--blender", blender,
                          "--output", str(Path(tmp) / "catalog_anchor-official.zip")], ROOT, TESTS_TIMEOUT_S)
    return (STATUS_PASSED if completed.returncode == 0 else STATUS_FAILED), _tail(completed)


BLENDER_SUITE_MARKER = "CATALOG_ANCHOR_BLENDER_INTEGRATION_OK"
BLENDER_FEATURES_MARKER = "CATALOG_ANCHOR_BLENDER_FEATURES_OK"
BLENDER_INTERCHANGE_MARKER = "CATALOG_ANCHOR_BLENDER_INTERCHANGE_OK"
BLENDER_EXPORT_OPTIONS_MARKER = "CATALOG_ANCHOR_BLENDER_EXPORT_OPTIONS_OK"
BLENDER_LOD_MATERIAL_MARKER = "CATALOG_ANCHOR_BLENDER_LOD_MATERIAL_OK"
INTEGRATION_SUITE = "tests/blender/run_suite.py"
FEATURES_SUITE = "tests/blender/run_suite_features.py"
INTERCHANGE_SUITE = "tests/blender/run_suite_interchange.py"
EXPORT_OPTIONS_SUITE = "tests/blender/run_suite_export_options.py"
LOD_MATERIAL_SUITE = "tests/blender/run_suite_lod_material.py"


def _blender_suite(blender: str, script: str = INTEGRATION_SUITE, marker: str = BLENDER_SUITE_MARKER) -> CheckResult:
    """Executa uma suíte ``tests/blender/*.py`` em Blender real (``--background --factory-startup``).

    Passa somente se o código de saída for 0 **e** o marcador final da suíte aparecer na saída.
    """
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    version = subprocess.run([blender, "--version"], capture_output=True, text=True, check=False, timeout=SUBPROCESS_TIMEOUT_S, env=env)
    first_line = (version.stdout.strip().splitlines() or ["versão desconhecida"])[0]
    completed = subprocess.run([blender, "--background", "--factory-startup", "--python", str(ROOT / script)],
                               cwd=ROOT, text=True, capture_output=True, check=False, timeout=TESTS_TIMEOUT_S, env=env)
    passed = completed.returncode == 0 and marker in completed.stdout
    detail = f"{first_line}: " + (f"{marker}" if passed else _tail(completed))
    return (STATUS_PASSED if passed else STATUS_FAILED), detail


def build_payload(checks: list[dict[str, str]]) -> dict[str, Any]:
    """Monta o relatório final a partir dos resultados."""
    failure_count = sum(check["status"] == STATUS_FAILED for check in checks)
    pending = any(check["status"] in PENDING_STATUSES for check in checks)
    return {
        "project": "Catalog Anchor",
        "version": tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {"python": sys.version.split()[0], "platform": platform.platform(), "executable": sys.executable},
        "overall": "failed" if failure_count else "passed_with_external_checks_pending" if pending else "passed",
        "failure_count": failure_count,
        "checks": checks,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI (códigos de saída no docstring do módulo)."""
    args = build_parser().parse_args(argv)
    payload = build_payload(run_checks(args))
    output = args.output.expanduser()
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"Relatório: {output}")
    return 1 if payload["failure_count"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
