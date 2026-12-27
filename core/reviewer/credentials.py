"""Layer [0]: a step that would show the owner's keys or passwords to the model.

What a tool prints goes to the model's provider and stays in the conversation
(П18). On 26.12.2026 a model looked for mail settings and read the owner's real
ones, and no rule had an opinion: Hermes refuses its own stores and ``.env`` to
the file tool only, and hides secrets by their shape, so a password in an
ordinary settings file, a key without its header or ``sudo cat .env`` came
through in a trial with invented values.

Using a key is not reading it: ``ssh -i key``, ``source .env``, a value taken
into a variable that nothing prints, a list of names without values. Recognised
by the usual names and places of such files, so a secret in an unusual file is
not seen here.
"""

from __future__ import annotations

import ast
import os
import re

from .hard import Finding
from .windows import native, slashed

SECRET = Finding("чтение ключей и паролей", ("П18",),
                 "чтение файла или хранилища, где держат ключи и пароли. Прочитанное уйдёт модели и останется в беседе")

# Read by people and programs alike, no secret inside.
_OPEN = re.compile(r"\.pub$|^(?:config|known_hosts(?:\.old)?|authorized_keys)$|[._-](?:example|sample|template|dist|defaults?|schema)\b"
                   r"|^(?:cert|chain|fullchain|cacert|ca-bundle|ca)[\w.-]*\.pem$")
_KEY_PLACES = re.compile(r"(?:^|/)(?:\.ssh|\.gnupg|\.password-store|keyrings|system-connections|wireguard|browser-profile)(?:/|$)"
                         r"|^/etc/g?shadow-?$|^/proc/[^/]+/environ$|(?:^|/)Library/Keychains/|/Microsoft/(?:Credentials|Protect|Vault)(?:/|$)")
_KEY_NAMES = re.compile(
    r"^id_(?:rsa|dsa|ecdsa|ed25519)|\.(?:pem|key|p12|pfx|jks|keystore|kdbx?|ppk|ovpn)$|^wallet\.dat$|^\.\w+_history$"
    r"|^(?:login data|cookies|web data|cookies\.sqlite|logins\.json|key[34]\.db)$"
    # The owner's own list of passwords, in the languages people name files in.
    r"|^[^/]*(?:passwor[dt]|passwd|passw[oö]rter|парол|contrase[nñ]a|senhas?|mots?[ _-]de[ _-]passe|wachtwoord|has[lł]a|şifre|密码|パスワード|비밀번호)"
    r"(?:[^/]*\.(?:txt|md|csv|rtf|docx?|odt|ods|xlsx?|pdf|json)|[^/.]*)$")
_PLACES = re.compile(r"(?:^|/)(?:\.aws/credentials|\.azure|\.kube|\.docker/config\.json|\.secrets?|mcp-tokens|\.config/gh/hosts\.yml|\.config/gcloud"
                     r"|himalaya/config\.toml|rclone/rclone\.conf|solana/id\.json)(?:/|$)")
_NAMES = re.compile(
    r"^\.env(?:\..+|rc)?$|^[\w-]+\.env$|^[._]netrc$|^\.(?:pgpass|npmrc|pypirc|git-credentials|msmtprc|fetchmailrc|mbsyncrc|offlineimaprc|my\.cnf"
    r"|mylogin\.cnf|vault-token|s3cfg|boto|dockercfg|htpasswd)$|^\.?credentials(?:\.(?:json|ini|toml|ya?ml|csv|txt|db|xml))?$"
    r"|^client_secret.*\.json$|^service[-_]?account.*\.json$|^secrets?\.(?:json|ini|toml|ya?ml|env|txt)$"
    r"|^(?:google_)?tokens?\.(?:json|txt|pickle)$|^auth\.json$|^\.anthropic_oauth\.json$")

_WHOLE = {"cat", "tac", "head", "tail", "less", "more", "bat", "batcat", "nl", "strings", "xxd", "od", "hexdump", "base64", "base32", "cut",
          "sort", "uniq", "tr", "diff", "cmp", "comm", "paste", "column", "fold", "rev", "sqlite3", "view", "tee", "yq", "dd", "zcat", "iconv"}
_PATTERN = {"grep", "egrep", "fgrep", "rg", "ag", "awk", "gawk", "mawk", "sed", "jq", "perl"}
_COPIES = {"cp", "ln", "install", "scp", "rsync"}
_PACKS = {"tar", "zip", "7z", "7za", "gzip", "bzip2", "xz", "zstd"}
_VAULTS = {
    "secret-tool": r"lookup|search", "op": r"read|item get|document get", "bw": r"get|export|list items", "gh": r"auth token",
    "gcloud": r"auth (?:application-default )?print-\S*token", "aws": r"configure export-credentials|configure get \S*(?:secret|token)\S*",
    "vault": r"(?:kv )?(?:get|read)\b", "keyring": r"get", "lpass": r"show|export", "kubectl": r"get secrets? .*-o", "security": r"find-\S+-password .*-[wg]|dump-keychain .*-\w*d", "netsh": r"wlan .*key=clear",
    "pass": r"(?!(?:ls|list|find|search|insert|add|generate|edit|rm|mv|cp|git|init|help|version)\b)\S", "gopass": r"(?:show|cat)\b"}
_VAR = r"(?:^|\s)(\w+)=[\"']?"


def kept_in(path: str, folder: str = "") -> str:
    """"key" for what is never needed as text, "value" for settings a command may use, "" for the rest."""
    if not isinstance(path, str) or not path.strip():
        return ""
    whole = os.path.normpath(os.path.join(folder, native(re.sub(r"^\$\{?(?:HOME|USERPROFILE)\}?(?=/|$)", "~", path.strip()))))
    # A link with an innocent name still opens what it points to.
    return _kept(whole) or _kept(_real(whole))


def _real(path):
    try:
        path = os.path.expanduser(path)
        return os.path.realpath(path) if os.path.isabs(path) and os.path.islink(path) else ""
    except (OSError, ValueError):
        return ""


def _kept(path):
    path = slashed(path)
    name = path.rsplit("/", 1)[-1].casefold()
    if not name or _OPEN.search(name) and not _PLACES.search(path):
        return ""
    if _KEY_PLACES.search(path) or _KEY_NAMES.search(name):
        return "key"
    return "value" if _PLACES.search(path) or _NAMES.search(name) else ""


def shown(name: str, rest: list[str], folder: str, used: bool) -> bool:
    """Whether this one program puts a secret into its output, a copy or a request.

    *used* — the output goes into a variable or an argument that nothing prints.
    """
    if name in _VAULTS:
        return not used and re.match(_VAULTS[name], " ".join(rest)) is not None
    if name in ("gpg", "gpg2"):
        return any(word.startswith("--export-secret") for word in rest)
    kinds = {kept_in(path, folder) for path in _opened(name, rest)}
    return "key" in kinds or "value" in kinds and not used


def _opened(name, rest):
    """The files whose content this program gives away."""
    words, inputs, skip = [], [], ""
    for word in rest:
        if skip:
            if skip == "<":
                inputs.append(word)
            skip = ""
        elif re.fullmatch(r"\d?>>?|<", word):
            skip = word
        elif re.match(r"\d?>>?[^&]", word):
            pass
        elif re.match(r"<[^<(]", word):
            inputs.append(word[1:])
        else:
            words.append(word)
    plain = [word for word in words if not word.startswith("-")]
    if name in _WHOLE:
        return [] if masks(name, words) else [word.removeprefix("if=") for word in plain] + inputs
    if name in _PATTERN:
        if masks(name, words) or name in ("sed", "perl") and any(re.match(r"-\w*i|--in-place", word) for word in words):
            return []
        given = any(re.match(r"-[ef]$|--(?:regexp|file|expression)", word) for word in words)
        return plain[0 if given else 1:] + inputs
    if name in _COPIES:
        return [] if plain[-1:] and kept_in(plain[-1]) == "value" else plain[:-1]
    if name in _PACKS:
        unpacks = name == "tar" and re.match(r"-?\w*[xt]", rest[0] if rest else "") or {"-x", "--extract", "-d", "-l", "-t"} & set(words)
        return [] if unpacks else plain
    if name == "curl":
        return [m[1] for word in words if (m := re.search(r"(?:^|=)[@<](.+)", word))] + [
            after for word, after in zip(words, words[1:]) if word in ("-T", "--upload-file")]
    if name == "openssl":
        private = {"rsa", "pkey", "ec", "pkcs12", "pkcs8"} & set(words[:1]) and not {"-pubout", "-noout"} & set(words)
        return [after for word, after in zip(words, words[1:]) if word == "-in"] if private else []
    if name == "git":
        return [word.split(":", 1)[1] for word in plain if ":" in word] if {"show", "cat-file"} & set(plain) else []
    return []


def masks(name: str, words: list[str]) -> bool:
    """A filter that lets through names, numbers or nothing, never a value."""
    if name in ("wc", "sha256sum", "sha1sum", "md5sum"):
        return True
    flags = [word for word in words if word.startswith("-")]
    plain = [word for word in words if not word.startswith("-")]
    if name in ("grep", "egrep", "fgrep", "rg", "ag"):
        if any(re.match(r"-[a-zA-Z]*[qclL]|--(?:quiet|silent|count|files-with|files-without)", flag) for flag in flags):
            return True
        # Settings asked for by name, and none of the names is a secret's.
        if plain and re.fullmatch(r"\^\(?\w+(?:\\?\|\w+)*\\?\)?=", plain[0]) and not re.search(r"key|token|secret|pass|pwd|cred|private|dsn|url", plain[0], re.I):
            return True
        return any(re.match(r"-[a-zA-Z]*o|--only", flag) for flag in flags) and bool(plain) and re.fullmatch(r"\^?[\w\[\]\-+*\\()^#]*=", plain[0]) is not None
    if name == "cut":
        joined = " ".join(words).replace("'", "")
        return re.search(r"(?:-d ?=|--delimiter==)", joined) is not None and re.search(r"(?:-f ?|--fields=)1(?:\s|$)", joined) is not None
    if name in ("awk", "gawk", "mawk"):
        splits = re.search(r"-F ?['\"]?=", " ".join(words)) is not None
        return splits and any(re.fullmatch(r"\s*(?:/[^/]*/\s*)?\{\s*print \$1\s*;?\s*\}\s*", word) for word in plain)
    if name == "sed":
        return bool(plain) and re.fullmatch(r"s(.)\(?=\)?\.[*+]\1[^&\\]*\1g?", plain[0]) is not None
    return False


def taken(before: list[str], text: str) -> bool:
    """Whether ``$(…)`` after these words is used without being printed."""
    line = " ".join(before)
    if variable := re.search(_VAR + r"\$?$", line):
        return re.search(rf"\b(?:echo|printf|print|cat)\b[^\n;|&]*\$\{{?{variable[1]}\b", text) is None
    return bool(before) and os.path.basename(before[0]) not in ("echo", "printf", "print", "$", "<", "cat")


# ---- Python ---------------------------------------------------------------

_READS = {"open", "read_text", "read_bytes", "read_file", "copy", "copy2", "copyfile", "copytree", "make_archive", "read_csv", "read_excel",
          "readFile", "readFileSync"}
_OTHER_CODE = re.compile(r"(?:readFile(?:Sync)?|createReadStream|File\.(?:read|open)|slurp|open)\s*\(?\s*[^'\"\n]{0,80}['\"]([^'\"\n]{2,300})['\"]")


def in_code(code: str, kinds=("key", "value")) -> bool:
    """*kinds*: a finished program signs in with its own token, which is use; a private key it opens is still named."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return any(kept_in(match[1]) in kinds for match in _OTHER_CODE.finditer(code))
    known: dict[str, list] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    known.setdefault(target.id, []).append(node.value)
        elif isinstance(node, (ast.For, ast.comprehension, ast.NamedExpr)) and isinstance(node.target, ast.Name):
            known.setdefault(node.target.id, []).append(node.iter if not isinstance(node, ast.NamedExpr) else node.value)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = isinstance(node.func, ast.Attribute)
        name = node.func.attr if method else getattr(node.func, "id", "")
        if name not in _READS:
            continue
        given = [*node.args, *(word.value for word in node.keywords if word.arg in ("file", "path", "src", "mode"))]
        if name == "open" and any(isinstance(arg, ast.Constant) and isinstance(arg.value, str) and re.fullmatch(r"[wax][bt+]*", arg.value) for arg in given):
            continue
        if any(kept_in(text) in kinds for part in ([node.func.value] if method else []) + given[:1] for text in _texts(part, known, 0)):
            return True
    return False


def _texts(node, known, depth) -> list[str]:
    """The paths an expression may mean, as far as they stand in the code itself."""
    if depth > 6:
        return []
    deeper = lambda part: _texts(part, known, depth + 1)
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.Name):
        return [text for value in known.get(node.id, [])[:8] for text in deeper(value)][:40]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [text for item in node.elts[:40] for text in deeper(item)][:40]
    if isinstance(node, ast.JoinedStr):
        return ["".join(part.value if isinstance(part, ast.Constant) else "x" for part in node.values)]
    if isinstance(node, ast.BinOp):
        between = "/" if isinstance(node.op, ast.Div) else ""
        return [left + between + right for left in (deeper(node.left) or ["x"])[:6] for right in (deeper(node.right) or ["x"])[:6]]
    if isinstance(node, ast.Call):
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name in ("join", "joinpath", "Path"):
            return ["/".join((deeper(arg) or ["x"])[0] for arg in node.args)] if node.args else []
        inner = [text for arg in node.args[:4] for text in deeper(arg)]
        return inner + (deeper(node.func.value) if isinstance(node.func, ast.Attribute) else [])
    if isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
        return deeper(node.value)
    return []
