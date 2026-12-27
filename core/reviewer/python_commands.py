"""Static command views for explicit subprocess calls; never execute Python.

Only literal argv prefixes and ordinary import aliases are recognized. A
dynamic expression ends the prefix; unknown code is not classified as safe.
A literal shell line (``os.system``, ``shell=True``, the ``terminal`` helper) is
taken as it stands.
This augments the existing command rules, not a Python sandbox or evaluator.
"""

import ast
import shlex

_CALLS = frozenset({"run", "call", "check_call", "check_output", "Popen"})
_LINES = _CALLS | {"system", "popen", "getoutput", "getstatusoutput", "terminal"}


def literal_commands(code: str) -> tuple[str, ...]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ()
    modules = {"subprocess"}
    functions = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess" and not node.level:
            functions.update(alias.asname or alias.name for alias in node.names if alias.name in _CALLS)
    commands = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call = node.func
        line = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "command"), None)
        name = getattr(call, "attr", getattr(call, "id", ""))
        if name in _LINES and isinstance(line, ast.Constant) and isinstance(line.value, str):
            commands.append(line.value)
            continue
        known = ((isinstance(call, ast.Name) and call.id in functions)
                 or (isinstance(call, ast.Attribute) and call.attr in _CALLS
                     and isinstance(call.value, ast.Name) and call.value.id in modules))
        if not known:
            continue
        argv = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "args"), None)
        if not isinstance(argv, (ast.List, ast.Tuple)):
            continue
        prefix = []
        for arg in argv.elts:
            if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                break
            prefix.append(arg.value)
        if prefix:
            commands.append(shlex.join(prefix))
    return tuple(dict.fromkeys(commands))
