"""Make a source image with Gemini (Nano Banana): one call, one image.

    python -m img2texcelle.gen generate data/design.jpg                           # -> data/design/design.jpg
    python -m img2texcelle.gen upscale data/cropped_images/design/design_bl.png   # -> data/design_bl_up/design_bl_up.jpg
    python -m img2texcelle.gen upscale data/x.png --prompt fom/detail.txt         # prompt: prompts/fom/detail.txt

`generate` turns a source image plus text into a new design, `upscale`
details and enlarges an existing image (a quarter from `img2texcelle.split`).
The prompt is the whole text of one file under prompts/: --prompt names it
relative to prompts/, default prompts/<subcommand>.txt; nothing is added to
it, and a missing or empty file is an error. Each subcommand has its own
default output name. Every call is independent: to fix a result, run gen
again on the output.

The image comes back as JPEG and is written unchanged to data/<name>/<name>.jpg
(name = the input's name for generate, <input>_up for upscale, or --name;
when data/<name>/ exists, <name>_2, <name>_3, ... so nothing is overwritten)
next to <name>_api.json, which records the model, settings, prompt, seed and
the input and output hashes. The input is not moved. The seed is always sent
and recorded (random unless --seed), so a result can be tried again with the
same seed; that gives a very close image, not an identical one.
"""

import argparse
import hashlib
import io
import json
import re
import secrets
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from PIL import Image

from . import gemini
from .workspace import data_dir, project_root

SUBCOMMANDS = {
    "generate": {"prompt": "generate.txt", "suffix": "", "model": "flash",
                 "help": "a new design from a source image and the prompt"},
    "upscale": {"prompt": "upscale.txt", "suffix": "_up", "model": "flash",
                "help": "detail and enlarge an existing image"},
}
PROMPTS_DIR = "prompts"
MIMES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
API_FORMAT = "img2texcelle-api"
API_VERSION = 2
SIZES = ["1K", "2K", "4K"]
INT32 = 2 ** 31


def read_prompt(root, name):
    """(path, text) of prompt file `name`, relative to <root>/prompts/; a
    missing or empty file is an error that lists the .txt files there."""
    prompts = root / PROMPTS_DIR
    path = prompts / name
    if not path.is_file():
        there = sorted(str(p.relative_to(prompts)) for p in prompts.rglob("*.txt"))
        raise SystemExit(f"ERROR: prompt file not found: {shown(path, root)} (the path is "
                         f"relative to {PROMPTS_DIR}/; there: {', '.join(there) or 'nothing'})")
    text = path.read_text().strip()
    if not text:
        raise SystemExit(f"ERROR: empty prompt: {shown(path, root)} is empty")
    return path, text


def free_run_dir(data, name):
    """data/<name>/, or the first free data/<name>_2/, _3, ..."""
    i = 1
    while True:
        run_dir = data / (name if i == 1 else f"{name}_{i}")
        if not run_dir.exists():
            return run_dir
        i += 1


def image_info(data):
    """(format, width, height) of encoded image bytes, or Nones when PIL cannot read them."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.format, img.width, img.height
    except OSError:
        return None, None, None


def shown(path, base):
    """`path` relative to `base` when inside it, else absolute."""
    try:
        return str(Path(path).relative_to(base))
    except ValueError:
        return str(path)


def run(command, src, *, prompt=None, model=None, size=None, aspect=None, thinking=None,
        seed=None, name=None, root=None, client=None):
    """One Gemini call on image file `src`; writes data/<name>/<name>.<ext> and
    <name>_api.json and returns (image path, json path, the JSON dict).
    `prompt` is the prompt file relative to prompts/ (default
    <command>.txt). `root` is the project root (prompts/, .env, data/);
    `client` replaces the real one (tests). Everything is checked before the
    call, and nothing is written unless an image comes back."""
    spec = SUBCOMMANDS[command]
    root = Path(root) if root else project_root()
    src = Path(src).resolve()
    if not src.is_file():
        raise SystemExit(f"ERROR: source image not found: {src}")
    data = src.read_bytes()
    fmt, width, height = image_info(data)
    if fmt not in MIMES:
        raise SystemExit(f"ERROR: {src} is {fmt or 'not an image'}; the API takes "
                         f"{', '.join(MIMES)}")

    prompt_path, prompt_text = read_prompt(root, prompt or spec["prompt"])

    model_id, max_size = gemini.resolve_model(model or spec["model"])
    size = size or max_size
    seed_source = "random" if seed is None else "user"
    if seed is None:
        seed = secrets.randbelow(INT32)
    config = gemini.build_config(size, aspect, seed, thinking)
    if client is None:
        client = gemini.make_client(gemini.load_api_key(root))

    settings = " ".join(v for v in (model_id, size, aspect) if v)
    if thinking:
        settings += f", thinking {thinking}"
    print(f"calling {settings}, seed {seed} ...", flush=True)
    created = datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.monotonic()
    out, mime, text, usage = gemini.edit_image(client, model_id, data, MIMES[fmt],
                                               prompt_text, config)
    seconds = time.monotonic() - t0

    run_dir = free_run_dir(data_dir(root), name or src.stem + spec["suffix"])
    run_dir.mkdir(parents=True)
    image = run_dir / (run_dir.name + gemini.image_ext(out, mime))
    image.write_bytes(out)
    _, out_w, out_h = image_info(out)
    info = {
        "format": API_FORMAT,
        "version": API_VERSION,
        "command": command,
        "model": model_id,
        "size": size,
        "aspect": aspect,
        "thinking": thinking,
        "seed": seed,
        "seed_source": seed_source,
        "prompt_file": shown(prompt_path, root),
        "prompt": prompt_text,
        "input": {"path": shown(src, root), "width": width, "height": height,
                  "sha256": hashlib.sha256(data).hexdigest()},
        "output": {"path": shown(image, root), "width": out_w, "height": out_h,
                   "sha256": hashlib.sha256(out).hexdigest(), "mime": mime},
        "model_text": text,
        "usage": usage,
        "created": created,
        "seconds": round(seconds, 1),
        "sdk": f"google-genai {version('google-genai')}",
    }
    json_path = run_dir / f"{run_dir.name}_api.json"
    json_path.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    print(f"{shown(image, Path.cwd())}  ({out_w}x{out_h}, {settings}, seed {seed}, "
          f"{seconds:.0f} s)")
    if text:
        print(f"model: {text}")
    return image, json_path, info


def seed_arg(value):
    seed = int(value)
    if not -INT32 <= seed < INT32:
        raise argparse.ArgumentTypeError(f"{value} is outside the 32-bit seed range")
    return seed


def aspect_arg(value):
    if not re.fullmatch(r"\d+:\d+", value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a ratio like 2:3")
    return value


def name_arg(value):
    if not value or Path(value).name != value or value in (".", ".."):
        raise argparse.ArgumentTypeError(f"{value!r} is not a plain folder name")
    return value


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("src", help="input image (jpg/png/webp); it is not moved")
    common.add_argument("--prompt", metavar="FILE", default=None,
                        help="prompt file relative to prompts/, e.g. fom/detail.txt; its whole "
                             "text is the prompt (default: <subcommand>.txt)")
    short = ", ".join(f"{k} = {v[0]}" for k, v in gemini.MODELS.items())
    common.add_argument("--model", default=None,
                        help=f"{short}, or any full model id (default pro)")
    common.add_argument("--size", type=str.upper, choices=SIZES, default=None,
                        help="image size (default: the model's largest, 4K for pro/flash, "
                             "1K for lite; not sent for an unknown model id)")
    common.add_argument("--aspect", type=aspect_arg, default=None,
                        help="aspect ratio, e.g. 2:3 (Pro 4K: 3392x5056); default: not sent, "
                             "the output follows the input's ratio")
    common.add_argument("--thinking", choices=["minimal", "high"], default=None,
                        help="thinking level (not sent unless given)")
    common.add_argument("--seed", type=seed_arg, default=None,
                        help="seed (default: random); always recorded in <name>_api.json, "
                             "the same seed gives a very close result")
    common.add_argument("--name", type=name_arg, default=None,
                        help="output name: data/<name>/<name>.jpg (default: the input's "
                             "name for generate, <input>_up for upscale)")
    p = argparse.ArgumentParser(
        prog="python -m img2texcelle.gen",
        description="One Gemini (Nano Banana) image call: input image + prompt -> "
                    "data/<name>/<name>.jpg + <name>_api.json. Nothing is overwritten "
                    "and the input is not moved. The key is read from GEMINI_API_KEY "
                    "or the project's .env.")
    sub = p.add_subparsers(dest="command", required=True)
    for cmd, spec in SUBCOMMANDS.items():
        sub.add_parser(cmd, parents=[common], help=spec["help"], description=spec["help"])
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        run(a.command, a.src, prompt=a.prompt, model=a.model, size=a.size, aspect=a.aspect,
            thinking=a.thinking, seed=a.seed, name=a.name)
    except gemini.GenerationError as e:
        raise SystemExit(f"ERROR: {e}")


if __name__ == "__main__":
    main()
