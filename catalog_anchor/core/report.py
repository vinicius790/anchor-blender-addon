"""Relatórios estruturados de validação, serializáveis e sem dependência de ``bpy``.

Propósito
    ``Issue`` é a unidade de resultado de toda regra; ``ValidationReport`` agrega issues de
    uma validação e oferece consultas, deduplicação e (de)serialização JSON estável.

Contratos
    * Códigos de issue são estáveis e em MAIÚSCULAS (``[A-Z][A-Z0-9_]*``); o construtor
      rejeita qualquer outro formato para que relatórios e manifestos permaneçam
      comparáveis entre versões.
    * A ordenação determinística usa ``Issue.sort_key``: caminho, severidade
      (erro < aviso < info), código e mensagem.
    * ``ValidationReport.to_dict`` mantém exatamente as chaves ``ok``, ``checked``,
      ``summary`` e ``issues`` (consumidas por manifestos e operadores).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TypedDict

#: Formato obrigatório dos códigos de issue.
ISSUE_CODE_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*")


class InvalidIssueError(ValueError):
    """Issue construída com nível, código, mensagem ou caminho inválidos."""


class ReportFormatError(ValueError):
    """Dicionário de relatório que não segue o formato de ``ValidationReport.to_dict``."""


class IssueLevel(str, Enum):
    """Severidade de uma issue; ``ERROR`` bloqueia exportação."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        """Ordem de severidade: 0 para erro, 1 para aviso, 2 para informação."""
        return _LEVEL_RANK[self]


_LEVEL_RANK: dict[IssueLevel, int] = {IssueLevel.ERROR: 0, IssueLevel.WARNING: 1, IssueLevel.INFO: 2}


class IssueDict(TypedDict):
    """Forma serializada de ``Issue``."""

    level: str
    code: str
    message: str
    path: str


class ReportDict(TypedDict):
    """Forma serializada de ``ValidationReport``."""

    ok: bool
    checked: int
    summary: str
    issues: list[IssueDict]


@dataclass(frozen=True)
class Issue:
    """Resultado individual de uma regra.

    Attributes:
        level: Severidade; textos ``"error"``/``"warning"``/``"info"`` são convertidos.
        code: Código estável em MAIÚSCULAS (por exemplo ``UV_OVERLAP``).
        message: Mensagem acionável em pt-BR.
        path: Objeto/datablock afetado ou pseudo-caminho (``<scene>``, ``<profile>``).

    Raises:
        InvalidIssueError: Algum campo fora do contrato.
    """

    level: IssueLevel
    code: str
    message: str
    path: str = ""

    def __post_init__(self) -> None:
        try:
            level = IssueLevel(self.level)
        except ValueError as exc:
            valid = ", ".join(item.value for item in IssueLevel)
            raise InvalidIssueError(f"Nível de issue inválido: {self.level!r} (válidos: {valid}).") from exc
        object.__setattr__(self, "level", level)
        if not isinstance(self.code, str) or ISSUE_CODE_PATTERN.fullmatch(self.code) is None:
            raise InvalidIssueError(
                f"Código de issue inválido: {self.code!r}; use MAIÚSCULAS, dígitos e '_' começando por letra (ex.: UV_OVERLAP)."
            )
        if not isinstance(self.message, str):
            raise InvalidIssueError(f"A mensagem da issue {self.code} deve ser texto; recebido: {type(self.message).__name__}.")
        if not isinstance(self.path, str):
            raise InvalidIssueError(f"O caminho da issue {self.code} deve ser texto; recebido: {type(self.path).__name__}.")

    def to_dict(self) -> IssueDict:
        """Serialização JSON com chaves fixas."""
        return {"level": self.level.value, "code": self.code, "message": self.message, "path": self.path}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Issue:
        """Reconstrói uma issue serializada por ``to_dict``.

        Raises:
            ReportFormatError: Chaves ausentes/extras.
            InvalidIssueError: Valores fora do contrato.
        """
        if not isinstance(data, Mapping):
            raise ReportFormatError(f"Issue serializada deve ser um objeto; recebido: {type(data).__name__}.")
        expected = {"level", "code", "message", "path"}
        missing, extra = sorted(expected - set(data)), sorted(set(data) - expected, key=str)
        if missing or extra:
            raise ReportFormatError(f"Issue serializada inválida: ausentes={missing}, desconhecidas={extra}.")
        return cls(data["level"], data["code"], data["message"], data["path"])

    def sort_key(self) -> tuple[str, int, str, str]:
        """Chave determinística: caminho, severidade, código e mensagem."""
        return (self.path, self.level.rank, self.code, self.message)


#: Nome usado pelos módulos de regras; é o mesmo tipo ``Issue``.
ValidationIssue = Issue


@dataclass
class ValidationReport:
    """Agregado mutável de issues de uma validação.

    Attributes:
        issues: Issues na ordem em que foram produzidas.
        checked: Quantidade de objetos inspecionados.
    """

    issues: list[Issue] = field(default_factory=list)
    checked: int = 0

    def add(self, issue: Issue) -> None:
        """Acrescenta uma issue."""
        self.issues.append(issue)

    def extend(self, issues: Iterable[Issue]) -> None:
        """Acrescenta issues preservando a ordem recebida."""
        self.issues.extend(issues)

    def extend_unique(self, issues: Iterable[Issue]) -> int:
        """Acrescenta apenas issues ainda ausentes do relatório (e não repetidas entre si).

        Args:
            issues: Issues a acrescentar, na ordem desejada.

        Returns:
            Quantidade efetivamente acrescentada.

        Raises:
            InvalidIssueError: Algum item não é :class:`Issue` (evita relatórios corrompidos).
        """
        seen = set(self.issues)
        added = 0
        for issue in issues:
            if not isinstance(issue, Issue):
                raise InvalidIssueError(f"Esperada uma Issue; recebido: {type(issue).__name__}.")
            if issue not in seen:
                seen.add(issue)
                self.issues.append(issue)
                added += 1
        return added

    def count_by_level(self) -> dict[str, int]:
        """Contagem por severidade com todas as chaves presentes (``error``, ``warning``, ``info``)."""
        counts = {level.value: 0 for level in IssueLevel}
        for issue in self.issues:
            counts[issue.level.value] += 1
        return counts

    def deduplicate(self) -> int:
        """Remove issues idênticas mantendo a primeira ocorrência.

        Returns:
            Quantidade de issues removidas.
        """
        seen: set[Issue] = set()
        unique: list[Issue] = []
        for issue in self.issues:
            if issue not in seen:
                seen.add(issue)
                unique.append(issue)
        removed = len(self.issues) - len(unique)
        self.issues[:] = unique
        return removed

    def sorted_issues(self) -> list[Issue]:
        """Issues em ordem determinística (``Issue.sort_key``)."""
        return sorted(self.issues, key=Issue.sort_key)

    def has_code(self, code: str) -> bool:
        """Indica se alguma issue usa ``code``."""
        return any(issue.code == code for issue in self.issues)

    def issues_with_code(self, code: str) -> list[Issue]:
        """Issues com o código ``code``, na ordem original."""
        return [issue for issue in self.issues if issue.code == code]

    def codes(self) -> tuple[str, ...]:
        """Códigos distintos presentes, em ordem alfabética."""
        return tuple(sorted({issue.code for issue in self.issues}))

    @property
    def errors(self) -> list[Issue]:
        """Issues de nível erro."""
        return [i for i in self.issues if i.level is IssueLevel.ERROR]

    @property
    def warnings(self) -> list[Issue]:
        """Issues de nível aviso."""
        return [i for i in self.issues if i.level is IssueLevel.WARNING]

    @property
    def infos(self) -> list[Issue]:
        """Issues informativas."""
        return [i for i in self.issues if i.level is IssueLevel.INFO]

    @property
    def ok(self) -> bool:
        """``True`` quando não há erros."""
        return not self.errors

    def summary(self) -> str:
        """Resumo de uma linha para logs e UI."""
        return f"checked={self.checked} errors={len(self.errors)} warnings={len(self.warnings)} infos={len(self.infos)}"

    def to_dict(self) -> ReportDict:
        """Serialização JSON estável (chaves ``ok``, ``checked``, ``summary``, ``issues``)."""
        return {"ok": self.ok, "checked": self.checked, "summary": self.summary(), "issues": [i.to_dict() for i in self.issues]}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ValidationReport:
        """Reconstrói um relatório produzido por ``to_dict`` (por exemplo, de um subprocesso).

        Raises:
            ReportFormatError: Estrutura inválida ou ``checked`` negativo.
            InvalidIssueError: Alguma issue fora do contrato.
        """
        if not isinstance(data, Mapping):
            raise ReportFormatError(f"Relatório serializado deve ser um objeto; recebido: {type(data).__name__}.")
        checked, issues = data.get("checked", 0), data.get("issues", [])
        if isinstance(checked, bool) or not isinstance(checked, int) or checked < 0:
            raise ReportFormatError(f"checked deve ser um inteiro não negativo; recebido: {checked!r}.")
        if not isinstance(issues, list):
            raise ReportFormatError("issues deve ser uma lista.")
        return cls(issues=[Issue.from_dict(item) for item in issues], checked=checked)

    def merge(self, other: ValidationReport) -> ValidationReport:
        """Novo relatório com as issues de ambos e a soma de ``checked``."""
        return ValidationReport(issues=[*self.issues, *other.issues], checked=self.checked + other.checked)


__all__ = [
    "ISSUE_CODE_PATTERN", "InvalidIssueError", "Issue", "IssueDict", "IssueLevel", "ReportDict",
    "ReportFormatError", "ValidationIssue", "ValidationReport",
]
