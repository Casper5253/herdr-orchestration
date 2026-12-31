import ast
import os
import re
from pathlib import Path

REPO = Path(__file__).parents[1]
EXCLUDED_DIRS = {".git", ".hx", ".artifacts", "__pycache__", "docs", "node_modules", "research", "tests"}
GATE_MODULE = "hx.close_seat"
EXEC_NAMES = {"run", "popen", "call", "check_call", "check_output", "system", "runner"}


def _excluded(path):
    return any(part.lower() in EXCLUDED_DIRS for part in path.parts)


def _source_files(root, suffix):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        relative = base.relative_to(root)
        dirnames[:] = [name for name in dirnames if not _excluded(relative / name)]
        for filename in filenames:
            path = base / filename
            if path.match(suffix) and not _excluded(path.relative_to(root)):
                found.append(path)
    return sorted(found)


def _module_name(root, path):
    return ".".join(path.relative_to(root).with_suffix("").parts)


def _walk_body(nodes):
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        yield from _walk_body(list(ast.iter_child_nodes(node)))


def _function_nodes(function):
    yield from _walk_body(list(ast.iter_child_nodes(function)))


def _constant_command(value):
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return bool(re.search(r"(?:^|\s)(?:hc\s+kill|herdr-app\s+do\s+terminal\.kill)(?:\s|$)", value.value))
    if isinstance(value, (ast.List, ast.Tuple)):
        parts = [part.value for part in value.elts if isinstance(part, ast.Constant) and isinstance(part.value, str)]
        if len(parts) != len(value.elts):
            return False
        return len(parts) >= 2 and parts[0] == "hc" and parts[1] == "kill" or (
            len(parts) >= 3 and parts[0] == "herdr-app" and parts[1] == "do" and parts[2] == "terminal.kill")
    return False


def _call_name(func):
    if isinstance(func, ast.Name):
        return func.id.lower()
    if isinstance(func, ast.Attribute):
        return func.attr.lower()
    return ""


def _direct_python_close(call):
    if isinstance(call.func, ast.Attribute) and call.func.attr == "_run":
        if call.args and isinstance(call.args[0], ast.Constant) and call.args[0].value == "kill":
            return True
    if _call_name(call.func) in EXEC_NAMES:
        return bool(call.args and _constant_command(call.args[0]))
    return False


def _dotted_parts(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return list(reversed(parts))
    return None


def _python_modules(root):
    modules = {}
    for path in _source_files(root, "*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        name = _module_name(root, path)
        functions = {}
        imports = {}
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports[alias.asname or alias.name.split(".")[0]] = ("module", alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                for alias in node.names:
                    imports[alias.asname or alias.name] = ("from", base, alias.name)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scan = list(_function_nodes(node))
            else:
                continue
            direct = any(isinstance(item, ast.Call) and _direct_python_close(item) for item in scan)
            calls = [item.func for item in scan if isinstance(item, ast.Call)]
            functions[node.name] = {"line": node.lineno, "direct": direct, "calls": calls}
        top_scan = [item for stmt in tree.body if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                    for item in _walk_body([stmt])]
        functions["<module>"] = {
            "line": 1,
            "direct": any(isinstance(item, ast.Call) and _direct_python_close(item) for item in top_scan),
            "calls": [item.func for item in top_scan if isinstance(item, ast.Call)],
        }
        modules[name] = {"path": path, "functions": functions, "imports": imports}
    return modules


def _resolve_python_call(func, module_name, modules, imports):
    parts = _dotted_parts(func)
    if not parts:
        return None
    functions = modules[module_name]["functions"]
    if len(parts) == 1:
        name = parts[0]
        if name in functions:
            return (module_name, name)
        imported = imports.get(name)
        if imported and imported[0] == "from":
            _, base, imported_name = imported
            candidate = f"{base}.{imported_name}" if base else imported_name
            if candidate in modules:
                return (candidate, "<module>")
            if base in modules:
                return (base, imported_name)
        return None
    first = parts[0]
    imported = imports.get(first)
    if imported:
        if imported[0] == "module":
            return (imported[1], parts[-1])
        _, base, imported_name = imported
        module = f"{base}.{imported_name}" if base else imported_name
        return (module, parts[-1])
    for index in range(len(parts) - 1, 0, -1):
        candidate = ".".join(parts[:index])
        if candidate in modules:
            return (candidate, parts[index])
    return None


def _python_findings(root):
    modules = _python_modules(root)
    close_capable = set()
    for module_name, module in modules.items():
        for function, data in module["functions"].items():
            if data["direct"] and module_name != GATE_MODULE:
                close_capable.add((module_name, function))
    changed = True
    while changed:
        changed = False
        for module_name, module in modules.items():
            for function, data in module["functions"].items():
                key = (module_name, function)
                if key in close_capable:
                    continue
                for call in data["calls"]:
                    target = _resolve_python_call(call, module_name, modules, module["imports"])
                    if target and target[0] != GATE_MODULE and target in close_capable:
                        close_capable.add(key)
                        changed = True
                        break
    findings = []
    for module_name, function in sorted(close_capable):
        module = modules[module_name]
        findings.append({
            "path": str(module["path"]), "line": module["functions"][function]["line"],
            "function": function, "kind": "python-close-bypass",
        })
    return findings


def _strip_ps_strings(line):
    out = []
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote == "'":
            if char == "'":
                if index + 1 < len(line) and line[index + 1] == "'":
                    index += 2
                    continue
                quote = None
                out.append("''")
            index += 1
            continue
        if quote == '"':
            if char == "`":
                index += 2
                continue
            if char == '"':
                quote = None
                out.append('""')
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _ps_function_map(lines):
    owners = {}
    current = "<script>"
    depth = 0
    for number, raw in enumerate(lines, 1):
        stripped = _strip_ps_strings(raw)
        match = re.match(r"\s*function\s+([A-Za-z_][\w-]*)", stripped, re.IGNORECASE)
        if match and depth == 0:
            current = match.group(1)
        owners[number] = current
        depth += stripped.count("{") - stripped.count("}")
        if depth <= 0 and current != "<script>":
            current = "<script>"
            depth = 0
    return owners


def _ps_direct(line):
    stripped = _strip_ps_strings(line)
    host_hc = r"(?:hc|\$hostTools(?:\.hc|\[\s*hc\s*\]))"
    host_app = r"(?:herdr-app|\$hostTools(?:\.herdr-app|\[[^\]]+\]))"
    executable_hc = rf"(?:^|[;&|]\s*)(?:&\s*)?{host_hc}\s+(?:kill|'')\b"
    executable_app = rf"(?:^|[;&|]\s*)(?:&\s*)?{host_app}\s+do\s+(?:terminal\.kill|'')\b"
    quote = "[\\\"']"
    array_hc = re.search(rf"@?\(\s*{quote}hc{quote}\s*,\s*{quote}kill{quote}", line, re.IGNORECASE)
    array_app = re.search(rf"{quote}herdr-app{quote}\s*,\s*{quote}do{quote}\s*,\s*{quote}terminal\.kill{quote}", line, re.IGNORECASE)
    return bool(re.search(executable_hc, stripped, re.IGNORECASE)
                or re.search(executable_app, stripped, re.IGNORECASE) or array_hc or array_app)


def _powershell_file_findings(path):
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    lines = text.splitlines()
    owners = _ps_function_map(lines)
    direct = {}
    calls = {}
    names = sorted(set(owners.values()) - {"<script>"})
    for number, line in enumerate(lines, 1):
        owner = owners[number]
        calls.setdefault(owner, set())
        stripped = _strip_ps_strings(line)
        if _ps_direct(line):
            direct.setdefault(owner, number)
        for name in names:
            if name == owner:
                continue
            if re.search(rf"(?:^|[;&|]\s*)(?:&\s*)?{re.escape(name)}\b", stripped, re.IGNORECASE):
                calls[owner].add(name)
    close_capable = set(direct)
    changed = True
    while changed:
        changed = False
        for owner, targets in calls.items():
            if owner not in close_capable and targets & close_capable:
                close_capable.add(owner)
                changed = True
    findings = []
    for owner in sorted(close_capable):
        findings.append({
            "path": str(path), "line": direct.get(owner, 1), "function": owner,
            "kind": "powershell-close-bypass",
        })
    if ("New-ScheduledTaskAction" in text or "Register-ScheduledTask" in text) and re.search(
            r"hc\s+kill|terminal\.kill", text, re.IGNORECASE):
        findings.append({"path": str(path), "line": 1, "function": "<scheduled>", "kind": "scheduled-close-bypass"})
    return findings


def find_close_bypasses(root):
    root = Path(root)
    findings = _python_findings(root)
    for path in _source_files(root, "*.ps1"):
        findings.extend(_powershell_file_findings(path))
    return findings


def test_repository_has_no_close_bypasses():
    assert find_close_bypasses(REPO) == []


def test_search_detects_python_wrapper_and_scheduled_powershell_seeds(tmp_path):
    tools = tmp_path / "tools"
    team = tmp_path / "team"
    tools.mkdir()
    team.mkdir()
    (tools / "seed.py").write_text(
        "def close_it(h):\n"
        "    return h._run('kill', 't9')\n"
        "def restart_wrapper(h):\n"
        "    return close_it(h)\n",
        encoding="utf-8",
    )
    (team / "Register-Seed.ps1").write_text(
        "$action = New-ScheduledTaskAction -Execute 'powershell' -Argument '-Command hc kill t9'\n",
        encoding="utf-8",
    )

    found = find_close_bypasses(tmp_path)

    assert any(item["path"].endswith("seed.py") and item["function"] == "close_it" for item in found)
    assert any(item["path"].endswith("seed.py") and item["function"] == "restart_wrapper" for item in found)
    assert any(item["path"].endswith("Register-Seed.ps1") for item in found)


def test_search_detects_a_cross_module_python_wrapper_seed(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "closer.py").write_text(
        "def close_it(h):\n"
        "    return h._run('kill', 't9')\n",
        encoding="utf-8",
    )
    (tools / "worker.py").write_text(
        "from tools import closer\n"
        "def restart_wrapper(h):\n"
        "    return closer.close_it(h)\n",
        encoding="utf-8",
    )

    found = find_close_bypasses(tmp_path)

    assert any(item["path"].endswith("worker.py") and item["function"] == "restart_wrapper" for item in found)


def test_search_ignores_advice_and_process_cleanup(tmp_path):
    tools = tmp_path / "tools"
    team = tmp_path / "team"
    tools.mkdir()
    team.mkdir()
    (tools / "advice.py").write_text(
        "def message():\n"
        "    print('hc kill t9')\n"
        "def cleanup(proc):\n"
        "    proc.kill()\n",
        encoding="utf-8",
    )
    (team / "Advice.ps1").write_text(
        "throw 'Lead command: herdr-app do terminal.kill --terminal t9'\n",
        encoding="utf-8",
    )

    assert find_close_bypasses(tmp_path) == []
