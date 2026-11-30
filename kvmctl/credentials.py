"""Read a password from a KEY=VALUE file. Never echo the value, or any line of the file."""

from __future__ import annotations

from pathlib import Path

from .errors import ConfigError


def read_password(path: Path, key: str) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read password_file {path}: {e.strerror}") from None
    found = None
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            # Do not quote the line: it may be a secret.
            raise ConfigError(f"{path} line {number}: not a KEY=VALUE line")
        name, value = stripped.split("=", 1)
        if name.strip() == key:
            found = value
    if found is None:
        raise ConfigError(f"{path}: no {key}= line")
    if not found:
        raise ConfigError(f"{path}: {key} is empty")
    if found[0] == "'":
        # Single quotes let a shell source the same file whatever characters the password holds; a shell takes
        # everything between them literally, so stripping the pair gives exactly what the shell would.
        if len(found) < 2 or found[-1] != "'" or "'" in found[1:-1]:
            raise ConfigError(f"{path}: {key} has unbalanced single quotes; write 'value' or the bare value")
        found = found[1:-1]
        if not found:
            raise ConfigError(f"{path}: {key} is empty")
    elif found[0] == '"':
        # A shell would still expand $, backticks and backslashes inside double quotes; this reader cannot match that.
        raise ConfigError(f"{path}: {key} is in double quotes; use single quotes or the bare value")
    return found
