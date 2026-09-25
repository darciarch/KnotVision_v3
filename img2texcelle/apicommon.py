"""What the two image APIs (gemini.py, openai_image.py) share; imports no SDK.

The error a failed call raises, the API key lookup (environment first, then
the project's .env; the key is never written anywhere) and the output file
extension.
"""

import mimetypes
import os
from pathlib import Path


class GenerationError(Exception):
    """The call failed or returned no image."""


def read_env_file(path):
    """KEY=VALUE pairs of a .env file (blank lines, # comments, `export `
    and surrounding quotes are handled)."""
    values = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_api_key(root, var):
    """The API key from environment variable `var`, else from <root>/.env."""
    key = os.environ.get(var, "").strip()
    env = Path(root) / ".env"
    if not key and env.is_file():
        key = read_env_file(env).get(var, "").strip()
    if not key:
        raise SystemExit(f"ERROR: no API key: set {var} in the environment "
                         f"(export {var}=...) or put a line {var}=... into {env}")
    return key


def image_ext(data, mime=None):
    """File extension from the magic bytes (.jpg / .png), else from the mime
    type, else .bin: a paid image is always written."""
    if data[:2] == b"\xff\xd8":
        return ".jpg"
    if data[:4] == b"\x89PNG":
        return ".png"
    ext = mimetypes.guess_extension(mime) if mime else None
    return ".jpg" if ext in (".jpe", ".jpeg") else (ext or ".bin")
