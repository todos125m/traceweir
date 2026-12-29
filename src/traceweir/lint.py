"""Conservative, syntactic hints for authors of speculative tools."""

import ast
from collections.abc import Iterator
from dataclasses import dataclass

from .codec import Doc, Invalid


@dataclass(order=True, frozen=True)
class Finding:
    line: int
    column: int
    code: str
    detail: str
    function: str

    def document(self) -> Doc:
        return {
            "line": self.line,
            "column": self.column,
            "rule": self.code,
            "detail": self.detail,
            "function": self.function,
        }


BLOCKING = frozenset(
    {
        "time.sleep",
        "subprocess.run",
        "subprocess.call",
        "requests.get",
        "requests.post",
        "input",
    }
)
EFFECTS = frozenset(
    {
        "print",
        "open",
        "os.remove",
        "os.rename",
        "os.replace",
        "shutil.copy",
        "os.mkdir",
    }
)
VARIABLE = frozenset(
    {
        "time.time",
        "time.monotonic",
        "random.random",
        "random.randint",
        "uuid.uuid4",
        "datetime.datetime.now",
    }
)
MUTATORS = frozenset(
    {
        "append",
        "remove",
        "update",
        "clear",
        "extend",
        "pop",
        "insert",
        "sort",
        "setdefault",
    }
)


def expression(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        left = expression(node.value)
        return left + "." + node.attr if left else node.attr
    return ""


def owned(node: ast.AST) -> Iterator[ast.AST]:
    queue = list(ast.iter_child_nodes(node))
    while queue:
        current = queue.pop()
        if isinstance(
            current,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef),
        ):
            continue
        yield current
        queue.extend(ast.iter_child_nodes(current))


class Reviewer(ast.NodeVisitor):
    def __init__(self) -> None:
        self.aliases: dict[str, str] = {}
        self.scope: list[str] = []
        self.asynchronous: list[bool] = []
        self.findings: list[Finding] = []

    def visit_Import(self, node: ast.Import) -> None:
        for entry in node.names:
            if entry.asname:
                self.aliases[entry.asname] = entry.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for entry in node.names:
            self.aliases[entry.asname or entry.name] = (
                f"{node.module}.{entry.name}"
            )

    def report(self, node: ast.stmt | ast.expr, code: str, detail: str) -> None:
        self.findings.append(
            Finding(
                node.lineno,
                node.col_offset + 1,
                code,
                detail,
                ".".join(self.scope) or "<module>",
            )
        )

    def function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        previous = self.aliases.copy()
        self.scope.append(node.name)
        self.asynchronous.append(isinstance(node, ast.AsyncFunctionDef))
        for default in [*node.args.defaults, *node.args.kw_defaults]:
            if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                self.report(
                    default,
                    "TW101",
                    "mutable default can leak values between attempts",
                )
        self.generic_visit(node)
        self.aliases = previous
        self.asynchronous.pop()
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.function(node)

    def visit_Call(self, node: ast.Call) -> None:
        target = expression(node.func)
        first, sep, rest = target.partition(".")
        full = self.aliases.get(first, first) + sep + rest
        if full in BLOCKING and self.asynchronous and self.asynchronous[-1]:
            self.report(node, "TW201", f"{full} can block cancellation")
        if full in EFFECTS or full.endswith(
            (".write_text", ".write_bytes", ".unlink")
        ):
            self.report(node, "TW202", f"{full} can repeat an external effect")
        if full in VARIABLE:
            self.report(node, "TW203", f"capture {full} as a plan input")
        if (
            target.startswith(("call.inputs.", "call.args."))
            and target.split(".")[-1] in MUTATORS
        ):
            self.report(
                node, "TW204", "mutating private input does not publish state"
            )
        if self.scope and target == self.scope[-1]:
            self.report(node, "TW205", "review recursion bound")
        if full == "asyncio.create_task":
            self.report(node, "TW206", "unowned task may outlive the attempt")
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        local = list(owned(node))
        if isinstance(node.test, ast.Constant) and bool(node.test.value):
            if not any(
                isinstance(n, (ast.Break, ast.Return, ast.Raise)) for n in local
            ):
                self.report(
                    node, "TW301", "constant loop without a visible exit"
                )
        if (
            self.asynchronous
            and self.asynchronous[-1]
            and not any(isinstance(x, ast.Await) for x in local)
        ):
            self.report(node, "TW302", "loop has no explicit suspension point")
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:
        self.report(node, "TW401", "global state is outside the version check")

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.report(node, "TW402", "closure state is outside the version check")

    def visit_Try(self, node: ast.Try) -> None:
        for handler in node.handlers:
            if handler.type is None or expression(handler.type) in {
                "BaseException",
                "asyncio.CancelledError",
            }:
                if not any(isinstance(n, ast.Raise) for n in owned(handler)):
                    self.report(
                        node,
                        "TW501",
                        "exception handler may swallow cancellation",
                    )
        self.generic_visit(node)


def inspect_python(source: str) -> list[Finding]:
    if len(source) > 512000:
        raise Invalid("source too large")
    try:
        tree = ast.parse(source)
        checker = Reviewer()
        checker.visit(tree)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise Invalid("cannot inspect Python syntax") from exc
    return sorted(checker.findings)
