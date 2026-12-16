#!/usr/bin/env python3
"""Calcula a próxima versão SemVer e monta o rascunho de notas de release a partir do CHANGELOG (P5-5).

Propósito
    Substitui o trabalho manual de decidir o número da versão e de transcrever commits para o CHANGELOG.
    Lê a versão atual de ``catalog_anchor/blender_manifest.toml``, a seção ``## Unreleased`` do CHANGELOG e,
    opcionalmente, um arquivo de assuntos de commit (um por linha, Conventional Commits).

Regras de versão (SemVer 2.0.0)
    * ``BREAKING CHANGE:`` em qualquer linha, ou tipo com ``!`` (``feat!:``, ``fix(ui)!:``) -> MAJOR.
    * ``feat`` -> MINOR. ``fix``, ``perf``, ``refactor``, ``revert``, ``docs``, ``test``, ``build``, ``ci``, ``chore``, ``style`` -> PATCH.
    * Sem nenhuma mudança reconhecida e sem ``--version``: erro ``NOTHING_TO_RELEASE``.
    * ``--version`` explícita precisa ser SemVer e maior que a versão atual (precedência SemVer).

Limites
    * Não executa git: o arquivo de commits é gerado por quem mantém o repositório
      (ex.: ``git log --format=%s > msgs.txt``) e passado com ``--commits``.
    * Sem ``--write`` nada é gravado. Com ``--write``, a seção ``## Unreleased`` é preservada vazia no topo,
      e o conteúdo atual vira ``## <versão> — <data>`` com os grupos gerados dos commits. Recusa se a versão
      já existir no arquivo. Revise a diferença com a ferramenta de controle de versão antes de publicar.
    * Não altera versões nos arquivos de código (``pyproject.toml``, ``blender_manifest.toml``, ``bl_info``):
      isso continua sendo verificado por ``tools/quality_gate.py`` (``check_version_consistency``).

Uso
    python tools/changelog_assist.py --changelog CHANGELOG.md --manifest catalog_anchor/blender_manifest.toml
    python tools/changelog_assist.py ... --commits msgs.txt --date 2026-12-20 --write
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from datetime import date as date_type
from pathlib import Path
from typing import Iterable

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_release import SemanticVersion  # noqa: E402  (mesma implementação SemVer usada pelo gate de release)

ROOT = TOOLS_DIR.parent
UNRELEASED_HEADING = re.compile(r"^## Unreleased\b.*$", re.MULTILINE)
LEVEL2_HEADING = re.compile(r"^## ", re.MULTILINE)
CONVENTIONAL = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<desc>\S.*)$")
BREAKING_LINE = re.compile(r"^BREAKING[ -]CHANGE:\s*(?P<desc>.*)$")
GROUPS = {
    "feat": "Adicionado",
    "fix": "Corrigido",
    "perf": "Alterado",
    "refactor": "Alterado",
    "style": "Alterado",
    "revert": "Removido",
    "docs": "Outros",
    "test": "Outros",
    "build": "Outros",
    "ci": "Outros",
    "chore": "Outros",
}
GROUP_ORDER = ("Quebra de compatibilidade", "Adicionado", "Alterado", "Corrigido", "Removido", "Outros")
BUMP_ORDER = {"none": 0, "patch": 1, "minor": 2, "major": 3}


class ChangelogError(ValueError):
    """Erro acionável da geração; ``code`` é estável e em MAIÚSCULAS."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Draft:
    """Rascunho calculado: versão atual, próxima, tipo de bump e grupos de notas."""

    current: str
    next_version: str
    bump: str
    groups: dict[str, tuple[str, ...]]


def read_manifest_version(manifest: Path) -> str:
    """Versão declarada em ``blender_manifest.toml``; deve ser SemVer válido."""
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ChangelogError(f"Não foi possível ler a versão em {manifest.name}: {exc}", code="MANIFEST_UNREADABLE") from exc
    version = data.get("version")
    if not isinstance(version, str):
        raise ChangelogError(f"{manifest.name} não declara 'version' como texto.", code="VERSION_MISSING")
    _semver(version, f"versão em {manifest.name}")
    return version


def _semver(text: str, where: str) -> SemanticVersion:
    try:
        return SemanticVersion.parse(text)
    except ValueError as exc:
        raise ChangelogError(f"{where} não é SemVer válido: {exc}", code="SEMVER_INVALID") from exc


#: Nível de bump exigido por tipo convencional. Tipos fora da tabela (docs, test, ci...) não liberam versão.
BUMP_BY_TYPE = {
    "feat": "minor",
    "fix": "patch", "perf": "patch", "refactor": "patch", "style": "patch", "revert": "patch",
}


def _raise_bump(current: str, required: str) -> str:
    return required if BUMP_ORDER[required] > BUMP_ORDER[current] else current


def classify_commit_lines(lines: Iterable[str]) -> tuple[str, dict[str, list[str]]]:
    """Classifica assuntos de commit: devolve o bump necessário e os itens por grupo.

    Regras: ``BREAKING CHANGE:`` ou ``tipo!:`` -> major; ``feat`` -> minor; ``fix``/``perf``/``refactor``/
    ``style``/``revert`` -> patch; ``docs``/``test``/``build``/``ci``/``chore`` entram só nas notas (``Outros``)
    e não liberam versão; linha sem tipo convencional -> patch (conservador).

    Args:
        lines: Uma mensagem por linha (``git log --format=%s``); linhas ``BREAKING CHANGE:`` também contam.

    Returns:
        ``(bump, grupos)`` em que ``bump`` é ``none``, ``patch``, ``minor`` ou ``major``.
    """
    bump = "none"
    groups: dict[str, list[str]] = {}
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        breaking = BREAKING_LINE.match(line)
        if breaking:
            bump = _raise_bump(bump, "major")
            groups.setdefault("Quebra de compatibilidade", []).append(breaking.group("desc") or line)
            continue
        match = CONVENTIONAL.match(line)
        if match is None:
            bump = _raise_bump(bump, "patch")
            groups.setdefault("Outros", []).append(line)
            continue
        kind = match.group("type").lower()
        scope = f"**{match.group('scope')}:** " if match.group("scope") else ""
        item = f"{scope}{match.group('desc')}"
        if match.group("bang"):
            bump = _raise_bump(bump, "major")
            groups.setdefault("Quebra de compatibilidade", []).append(item)
            continue
        bump = _raise_bump(bump, BUMP_BY_TYPE.get(kind, "none"))
        groups.setdefault(GROUPS.get(kind, "Outros"), []).append(item)
    return bump, groups


def next_version(current: str, bump: str) -> str:
    """Próxima versão a partir de ``current`` e do bump (``patch``, ``minor`` ou ``major``)."""
    version = SemanticVersion.parse(current)
    if bump == "major":
        return f"{version.major + 1}.0.0"
    if bump == "minor":
        return f"{version.major}.{version.minor + 1}.0"
    if bump == "patch":
        return f"{version.major}.{version.minor}.{version.patch + 1}"
    raise ChangelogError("Nenhuma mudança reconhecida para gerar versão.", code="NOTHING_TO_RELEASE")


def unreleased_body(changelog: str) -> tuple[int, int, str]:
    """Posição (início e fim do texto) da seção ``## Unreleased`` e o corpo sem o cabeçalho.

    Raises:
        ChangelogError: Não há seção ``## Unreleased`` no CHANGELOG.
    """
    heading = UNRELEASED_HEADING.search(changelog)
    if heading is None:
        raise ChangelogError("CHANGELOG sem seção '## Unreleased'; nada a versionar.", code="UNRELEASED_MISSING")
    following = LEVEL2_HEADING.search(changelog, heading.end())
    end = following.start() if following else len(changelog)
    body_start = heading.end()
    return heading.start(), end, changelog[body_start:end].strip("\n")


def build_draft(changelog: str, manifest_version: str, commit_lines: Iterable[str] = (), *, version: str | None = None) -> Draft:
    """Calcula versão e grupos a partir do CHANGELOG, do manifesto e dos commits.

    Raises:
        ChangelogError: Versão explícita inválida ou não maior que a atual, ou nada a liberar.
    """
    current = manifest_version
    _semver(current, "versão atual")
    bump, groups = classify_commit_lines(commit_lines)
    if version is not None:
        proposed = _semver(version, "--version")
        if not proposed.precedence_key() > SemanticVersion.parse(current).precedence_key():
            raise ChangelogError(f"--version {version} precisa ser maior que a versão atual {current}.", code="VERSION_NOT_GREATER")
        target = version
        bump = "explicit"
    else:
        if bump == "none":
            raise ChangelogError(
                "Nenhum commit exige nova versão (feat/fix/BREAKING). Informe a versão com --version se quiser liberar mesmo assim.",
                code="NOTHING_TO_RELEASE",
            )
        target = next_version(current, bump)
    if re.search(rf"^## {re.escape(target)}\b", changelog, re.MULTILINE):
        raise ChangelogError(f"A versão {target} já existe no CHANGELOG.", code="VERSION_ALREADY_RELEASED")
    return Draft(current=current, next_version=target, bump=bump, groups={key: tuple(value) for key, value in groups.items()})


def render_release(draft: Draft, body: str, release_date: str) -> str:
    """Bloco ``## <versão> — <data>`` com o corpo original do Unreleased e os grupos gerados."""
    lines = [f"## {draft.next_version} — {release_date}", ""]
    if body.strip():
        lines.extend([body.strip(), ""])
    for group in GROUP_ORDER:
        items = draft.groups.get(group)
        if not items:
            continue
        lines.append(f"### {group}")
        lines.extend(f"- {item}" for item in items)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def apply_release(changelog: str, draft: Draft, release_date: str) -> str:
    """Novo texto do CHANGELOG: ``## Unreleased`` vazio no topo e o bloco da versão no lugar do conteúdo antigo."""
    start, end, body = unreleased_body(changelog)
    block = render_release(draft, body, release_date)
    head = changelog[:start]
    tail = changelog[end:]
    return f"{head}## Unreleased\n\n{block}\n{tail.lstrip(chr(10))}".rstrip("\n") + "\n"


def _format_draft(draft: Draft, release_date: str) -> str:
    lines = [f"Versão atual: {draft.current} · próxima: {draft.next_version} · bump: {draft.bump}", ""]
    lines.append(render_release(draft, "", release_date).rstrip())
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI. Exit codes: ``0`` ok, ``1`` erro de regra (ver ``code``), ``2`` uso inválido."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    parser.add_argument("--manifest", type=Path, default=ROOT / "catalog_anchor" / "blender_manifest.toml")
    parser.add_argument("--commits", type=Path, default=None, help="Arquivo com um assunto de commit por linha.")
    parser.add_argument("--version", default=None, help="Versão explícita (SemVer, maior que a atual).")
    parser.add_argument("--date", default=None, help="Data de release AAAA-MM-DD (padrão: hoje).")
    parser.add_argument("--write", action="store_true", help="Grava o CHANGELOG (sem isso, só imprime o rascunho).")
    args = parser.parse_args(argv)
    try:
        release_date = args.date or date_type.today().isoformat()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", release_date):
            raise ChangelogError("--date deve estar no formato AAAA-MM-DD.", code="DATE_INVALID")
        changelog = args.changelog.read_text(encoding="utf-8-sig")
        manifest_version = read_manifest_version(args.manifest)
        commit_lines = args.commits.read_text(encoding="utf-8-sig").splitlines() if args.commits else []
        draft = build_draft(changelog, manifest_version, commit_lines, version=args.version)
        print(_format_draft(draft, release_date))
        if args.write:
            args.changelog.write_text(apply_release(changelog, draft, release_date), encoding="utf-8", newline="\n")
            print(f"\nCHANGELOG atualizado: {args.changelog}")
    except ChangelogError as exc:
        print(f"erro ({exc.code}): {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"erro (IO): {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
