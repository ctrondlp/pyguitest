#!/usr/bin/env python3
"""Classify every capability each backend declares as probed or asserted.

`gui.supports()` is the contract the whole API is shaped around: the package
does not promise everything works everywhere, it promises to say what this
session can do. That promise is only as good as the declarations behind it, so
this asks the one question nothing else does -- for each capability on each
backend, is it *detected at runtime* or *asserted* because the platform is
assumed to provide it?

Neither answer is wrong by itself. An assertion is right whenever constructing
the backend already proves the capability: `x11` verifies the XTEST extension
before it exists at all, so its input claims cannot be false. An assertion is
wrong when the backend can exist while the capability does not -- which is how
X11 came to declare four window operations that silently did nothing with no
window manager running.

Static analysis rather than calling `capabilities()`: `win32`, `uia`, `macos`
and `macquartz` cannot be constructed off their platforms, and a live call
would only ever report this one machine.

**A set under evaluation carries its condition per capability**, not as one
flag for the expression. Anything else loses the distinction in the shapes
that matter: a capability added unconditionally and then re-added inside an
`if` is still unconditional, one that survives only one branch of an `if`/
`else` is not, and one discarded outright was never claimed at all. Claims are
therefore recorded from what the `return` actually yields rather than at each
mutation, and any expression shape this cannot read is reported rather than
dropped -- a table that quietly under-reports is worse than no table.

Run it to see the current split:

    python3 scripts/capability-audit.py

`tests/test_capability_truthfulness.py` is the guard that keeps it honest: it
fails when a shape stops being analysable, and when a new unconditional claim
appears without being reviewed.
"""

from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKENDS = ROOT / "src" / "pyguitest" / "backends"

# Aggregates and stubs rather than a backend's own claim: the composite is the
# union of its members (each audited in its own right), and the base class
# declares nothing.
SKIP = {("base.py", "GUIBackend"), ("composite.py", "CompositeBackend")}

# A set read off the live device or tool (`self._device.capabilities`). Its
# members are unknowable statically, and anything intersected with it is
# runtime-determined -- the strongest form of the claim, not a gap in this
# analysis. `eiinput` and the CLI-tool adapter both derive their sets this way.
RUNTIME = "<runtime>"

# The only calls whose argument is the set itself. Any other call could return
# anything, and unwrapping it would invent a declaration.
SET_CONSTRUCTORS = {"CapabilitySet", "frozenset", "set"}

PROBED = "probed"
UNCONDITIONAL = "unconditional"

# A "value" below is dict[capability name -> conditional?]. True means the
# capability is only in the set on some path through the function.
Value = dict


def union(left: Value, right: Value) -> Value:
    """Both sets together: unconditional in either is unconditional."""
    merged = dict(left)
    for cap, conditional in right.items():
        merged[cap] = conditional and merged.get(cap, True)
    return merged


def alternatives(left: Value, right: Value) -> Value:
    """One set or the other, not both -- an if/else, or two returns.

    Membership survives unconditionally only where both paths agree on it;
    anything present on one path alone is conditional by construction.
    """
    merged = {}
    for cap in set(left) | set(right):
        if cap in left and cap in right:
            merged[cap] = left[cap] or right[cap]
        else:
            merged[cap] = True
    return merged


def without(left: Value, removed: Value, decl: Declaration) -> Value:
    """`left` minus `removed`, by how certain each removal is.

    A capability removed unconditionally is not claimed at all -- it is
    withheld, and that is worth recording separately. One removed only on some
    path is still *present* on the others, so it stays, conditionally: x11
    drops the manager-dependent four only where no manager is running.
    """
    kept = {}
    for cap, conditional in left.items():
        if cap not in removed:
            kept[cap] = conditional
        elif removed[cap]:
            kept[cap] = True
        else:
            decl.withheld.add(cap)
    return kept


class Declaration:
    """What one `capabilities` body claims, and under what condition."""

    def __init__(self, module: str, backend: str):
        """An empty declaration for the backend in `module`."""
        self.module = module
        self.backend = backend
        self.caps: dict[str, str] = {}
        self.withheld: set[str] = set()
        self.unmodelled: list[str] = []

    @property
    def unconditional(self) -> frozenset[str]:
        """Capabilities claimed whatever the machine answers."""
        return frozenset(c for c, how in self.caps.items() if how == UNCONDITIONAL)

    @property
    def probed(self) -> frozenset[str]:
        """Capabilities claimed only behind a runtime check."""
        return frozenset(c for c, how in self.caps.items() if how == PROBED)

    def returns(self, value: Value, conditional: bool) -> None:
        """Record a `return` of `value`, reached conditionally or not."""
        for cap, own in value.items():
            if cap == RUNTIME:
                continue
            how = PROBED if (conditional or own) else UNCONDITIONAL
            # Two returns are alternative paths: a capability that is
            # unconditional on one and absent from the other is conditional
            # overall, so a weaker answer never loses to a stronger one.
            if self.caps.get(cap) == PROBED:
                continue
            self.caps[cap] = how

    def cannot_read(self, node: ast.AST, what: str) -> None:
        """Record a shape this analysis does not model."""
        self.unmodelled.append(f"line {getattr(node, 'lineno', 0)}: {what}")


def _cap_name(node: ast.AST) -> str | None:
    """`Capability.X` -> "X", else None."""
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "Capability"
    ):
        return node.attr
    return None


def _literal(node: ast.AST) -> Value | None:
    """The capabilities in a set/tuple/list literal, or None."""
    if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
        names = {}
        for item in node.elts:
            name = _cap_name(item)
            if name is None:
                return None
            names[name] = False
        return names
    return None


def _called_name(node: ast.Call) -> str | None:
    """The bare name of whatever is being called."""
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _module_constants(tree: ast.Module) -> dict[str, Value]:
    """Module-level names bound to a set of capabilities.

    Unwraps `frozenset({...})` and `CapabilitySet({...})` and resolves unions
    of constants defined earlier: `macos.py` builds `_UNGATED` with a frozenset
    call, and not following that reported the whole backend as claiming nothing.
    """
    found: dict[str, Value] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                value = _constant(node.value, found)
                if value:
                    found[target.id] = value
    return found


def _constant(node: ast.AST, known: dict[str, Value]) -> Value | None:
    """A module-level capability-set expression, or None."""
    literal = _literal(node)
    if literal is not None:
        return literal
    if isinstance(node, ast.Call) and _called_name(node) in SET_CONSTRUCTORS:
        return _constant(node.args[0], known) if node.args else {}
    if isinstance(node, ast.Name):
        value = known.get(node.id)
        return dict(value) if value else None
    if isinstance(node, ast.BinOp):
        left, right = _constant(node.left, known), _constant(node.right, known)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.BitOr):
            return union(left, right)
        if isinstance(node.op, ast.Sub):
            return {c: v for c, v in left.items() if c not in right}
        if isinstance(node.op, ast.BitAnd):
            return {c: v for c, v in left.items() if c in right}
    return None


def _evaluate(
    node: ast.AST,
    consts: dict[str, Value],
    decl: Declaration,
    scope: dict[str, Value],
) -> Value:
    """The capabilities an expression yields, each with its own condition."""
    if node is None:
        return {}
    literal = _literal(node)
    if literal is not None:
        return literal
    if isinstance(node, ast.Name):
        # Local bindings shadow module constants, exactly as they do at
        # runtime: a body that rebinds `_COMMON` means its own value, and
        # reading the module's would report a set the function never returns.
        for source in (scope, consts):
            if node.id in source:
                return dict(source[node.id])
        # An import, or a constant built in a shape `_module_constants` does
        # not resolve. Returning empty here would silently drop every claim in
        # the return *and* leave no diagnostic, so both guards would pass.
        decl.cannot_read(node, f"unresolved name {node.id}")
        return {}
    if isinstance(node, ast.Call):
        name = _called_name(node)
        if name not in SET_CONSTRUCTORS:
            # Could return anything; unwrapping its first argument would
            # invent a declaration, and returning empty would hide one.
            decl.cannot_read(node, f"call to {name or 'an expression'}()")
            return {}
        return _evaluate(node.args[0], consts, decl, scope) if node.args else {}
    if isinstance(node, ast.BinOp):
        left = _evaluate(node.left, consts, decl, scope)
        right = _evaluate(node.right, consts, decl, scope)
        if isinstance(node.op, ast.Sub):
            return without(left, right, decl)
        if isinstance(node.op, ast.BitOr):
            return union(left, right)
        if isinstance(node.op, ast.BitAnd):
            # Narrowed by a set only the live device knows: every survivor is
            # runtime-determined, however it was added above.
            if RUNTIME in left or RUNTIME in right:
                narrowed = union(left, right)
                narrowed.pop(RUNTIME, None)
                return dict.fromkeys(narrowed, True)
            return {c: left[c] or right[c] for c in set(left) & set(right)}
        decl.cannot_read(node, f"BinOp {type(node.op).__name__}")
        return union(left, right)
    if isinstance(node, ast.IfExp):
        # One branch or the other, so only what both agree on is certain.
        return alternatives(
            _evaluate(node.body, consts, decl, scope),
            _evaluate(node.orelse, consts, decl, scope),
        )
    if isinstance(node, ast.Attribute):
        # `self._device.capabilities` / `self.tool.capabilities`: read live.
        return {RUNTIME: False}
    decl.cannot_read(node, type(node).__name__)
    return {}


def _walk(
    body: list[ast.stmt],
    consts: dict[str, Value],
    decl: Declaration,
    conditional: bool,
    scope: dict[str, Value],
) -> None:
    """Interpret a `capabilities` body: assignments, mutations, ifs, returns."""
    statements = list(body)
    for index, statement in enumerate(statements):
        # An `if` that returns, followed by more statements, is an if/else
        # written without the `else`. macos.py's gated return is exactly that,
        # and reading it as a bare `if` marks its ungated half probed.
        if (
            isinstance(statement, ast.If)
            and not statement.orelse
            and statement.body
            and isinstance(statement.body[-1], ast.Return)
            and index + 1 < len(statements)
        ):
            implicit = ast.If(
                test=statement.test,
                body=statement.body,
                orelse=statements[index + 1 :],
            )
            _branch(implicit, consts, decl, conditional, scope)
            return
        _statement(statement, consts, decl, conditional, scope)


def _branch(
    node: ast.If,
    consts: dict[str, Value],
    decl: Declaration,
    conditional: bool,
    scope: dict[str, Value],
) -> None:
    """An if/else: only what both branches agree on is unconditional."""
    taken = Declaration(decl.module, decl.backend)
    other = Declaration(decl.module, decl.backend)
    yes_scope, no_scope = dict(scope), dict(scope)
    _walk(node.body, consts, taken, False, yes_scope)
    _walk(node.orelse, consts, other, False, no_scope)
    decl.withheld |= taken.withheld | other.withheld
    decl.unmodelled += taken.unmodelled + other.unmodelled

    # Bindings made inside the branches have to come back out, or a set built
    # in both branches and returned after the `if` reads as empty.
    for name in set(yes_scope) | set(no_scope):
        if name in yes_scope and name in no_scope:
            scope[name] = alternatives(yes_scope[name], no_scope[name])
        else:
            merged = yes_scope.get(name) or no_scope.get(name) or {}
            scope[name] = dict.fromkeys(merged, True)

    for cap in set(taken.caps) | set(other.caps):
        in_both = cap in taken.caps and cap in other.caps
        either_probed = PROBED in (taken.caps.get(cap), other.caps.get(cap))
        decl.returns({cap: conditional or not in_both or either_probed}, False)


def _statement(
    statement: ast.stmt,
    consts: dict[str, Value],
    decl: Declaration,
    conditional: bool,
    scope: dict[str, Value],
) -> None:
    """One statement of a `capabilities` body."""
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target = statement.targets[0]
        if isinstance(target, ast.Name):
            value = _evaluate(statement.value, consts, decl, scope)
            if conditional:
                # The assignment may not run, so whatever was bound before
                # survives on the path that skips it: `caps = {X}` then
                # `if flag: caps = set()` still returns X when flag is false.
                value = alternatives(scope.get(target.id, {}), value)
            scope[target.id] = value
    elif isinstance(statement, ast.AugAssign) and isinstance(
        statement.target, ast.Name
    ):
        _augmented(statement, consts, decl, conditional, scope)
    elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
        _mutation(statement.value, consts, decl, conditional, scope)
    elif isinstance(statement, ast.If):
        if statement.orelse:
            _branch(statement, consts, decl, conditional, scope)
        else:
            _walk(statement.body, consts, decl, True, scope)
    elif isinstance(statement, ast.Return):
        decl.returns(_evaluate(statement.value, consts, decl, scope), conditional)
    elif isinstance(statement, ast.Try):
        # A handler, `else` or `finally` can each return a different set, and
        # reading only the success path would report its capabilities as
        # certain. Reported rather than guessed until the paths are modelled.
        decl.cannot_read(statement, "try/except")
    elif isinstance(statement, (ast.For, ast.While, ast.With)):
        _walk(statement.body, consts, decl, conditional, scope)


def _augmented(
    statement: ast.AugAssign,
    consts: dict[str, Value],
    decl: Declaration,
    conditional: bool,
    scope: dict[str, Value],
) -> None:
    """`capabilities |= ...` or `capabilities -= ...`."""
    name = statement.target.id  # type: ignore[union-attr]
    changed = _evaluate(statement.value, consts, decl, scope)
    if conditional:
        changed = dict.fromkeys(changed, True)
    current = scope.setdefault(name, {})
    if isinstance(statement.op, ast.Sub):
        scope[name] = without(current, changed, decl)
    elif isinstance(statement.op, ast.BitOr):
        scope[name] = union(current, changed)
    elif isinstance(statement.op, ast.BitAnd):
        # `&=` drops whatever is not on both sides. Treating it as a union --
        # which every operator but `-=` used to get -- keeps claims the
        # function does not return.
        narrowed = {c: current[c] or changed[c] for c in set(current) & set(changed)}
        scope[name] = alternatives(current, narrowed) if conditional else narrowed
    else:
        decl.cannot_read(statement, f"AugAssign {type(statement.op).__name__}")


def _mutation(
    call: ast.Call,
    consts: dict[str, Value],
    decl: Declaration,
    conditional: bool,
    scope: dict[str, Value],
) -> None:
    """`capabilities.add(...)` / `.update(...)` / `.discard(...)`."""
    if not (
        isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
    ):
        return
    variable, method = call.func.value.id, call.func.attr
    if method not in {"add", "update", "discard", "remove"}:
        return
    arguments: Value = {}
    for argument in call.args:
        name = _cap_name(argument)
        one = {name: False} if name else _evaluate(argument, consts, decl, scope)
        arguments = union(arguments, one)
    if conditional:
        arguments = dict.fromkeys(arguments, True)
    current = scope.setdefault(variable, {})
    if method in {"add", "update"}:
        scope[variable] = union(current, arguments)
    else:
        scope[variable] = without(current, arguments, decl)


def analyse_source(source: str, module: str = "<snippet>") -> Declaration:
    """The declaration in one `capabilities` body, given its source.

    The seam the shape tests use: each of the constructs this analysis has to
    get right can then be stated as a few lines of the real thing rather than
    waited for in a backend.
    """
    tree = ast.parse(source)
    consts = _module_constants(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "capabilities":
            decl = Declaration(module, "Snippet")
            _walk(node.body, consts, decl, False, {})
            return decl
    raise ValueError("no capabilities() in the given source")


def analyse() -> dict[tuple[str, str], Declaration]:
    """Every backend's capability declaration, keyed by (module, class)."""
    table: dict[tuple[str, str], Declaration] = {}
    for path in sorted(BACKENDS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        consts = _module_constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for member in node.body:
                if not isinstance(member, ast.FunctionDef):
                    continue
                if member.name != "capabilities":
                    continue
                if (path.name, node.name) in SKIP:
                    continue
                decl = Declaration(path.name, node.name)
                _walk(member.body, consts, decl, False, {})
                table[(path.name, node.name)] = decl
    return table


def main() -> int:
    """Print the split, per backend, and name anything unreadable."""
    table = analyse()
    if not table:
        print("no capabilities() declarations found", file=sys.stderr)
        return 1

    claims = sum(len(d.caps) for d in table.values())
    probed = sum(len(d.probed) for d in table.values())
    distinct = len({c for d in table.values() for c in d.caps})
    print(f"backends declaring: {len(table)}")
    print(f"claims: {claims}  ({probed} probed, {claims - probed} unconditional)")
    print(f"distinct capabilities claimed: {distinct}")

    unmodelled = {k: d.unmodelled for k, d in table.items() if d.unmodelled}
    if unmodelled:
        print("\n== UNMODELLED (the table is incomplete until these are read) ==")
        for (module, backend), notes in sorted(unmodelled.items()):
            for note in notes:
                print(f"  {module} {backend}: {note}")

    print("\n== PER BACKEND ==")
    for (module, backend), decl in sorted(table.items()):
        print(f"\n{backend}  ({module})")
        print(f"  unconditional: {', '.join(sorted(decl.unconditional)) or '-'}")
        print(f"  probed:        {', '.join(sorted(decl.probed)) or '-'}")
        if decl.withheld:
            print(f"  withheld:      {', '.join(sorted(decl.withheld))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
