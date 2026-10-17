"""Make a source image with Google Gemini (Nano Banana) or OpenAI (GPT Image):
one call, one image.

    python -m img2texcelle.gen generate data/design.jpg                 # -> data/design/design_gen.jpg (the input moved to data/design/)
    python -m img2texcelle.gen upscale data/design/design_bl.png        # -> data/design/design_bl_up.jpg
    python -m img2texcelle.gen upscale data/x/x.png --prompt carpet/detail.txt   # prompt: prompts/carpet/detail.txt
    python -m img2texcelle.gen upscale data/x/x.png --provider openai --prompt openai/upscale.txt   # -> data/x/x_up.png

`generate` turns a source image plus text into a new design, `upscale`
details and enlarges an existing image (a quarter from `img2texcelle.split`).
The prompt is the whole text of one file under prompts/: --prompt names it
relative to prompts/, default prompts/<subcommand>.txt; nothing is added to
it, and a missing or empty file is an error. Each subcommand has its own
default output name. Every call is independent: to fix a result, run gen
again on the output.

--provider picks the API (google by default). Some flags belong to one
provider only (--size 1K/2K/4K, --thinking and --seed to google; --size WxH,
--quality and --fidelity to openai), and a flag the chosen provider does not
take, or a model of the other provider, is an error before the call.

The image comes back as JPEG (google) or PNG (openai) and is written unchanged
as <name>.jpg / .png into the input's folder (`workspace.home_dir`: next to an
input already in a folder under data/, else data/<input>/, where the input is
moved) together with <name>_api.json, which records the provider, model,
settings, prompt, seed and the input and output hashes. name = <input>_gen for
generate, <input>_up for upscale, or --name; when it is taken, <name>_2,
<name>_3, ... so nothing is overwritten. The Google seed is always sent and recorded (random
unless --seed), so a result can be tried again with the same seed; that gives
a very close image, not an identical one. The OpenAI API has no seed.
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

from . import gemini, openai_image
from .apicommon import GenerationError, image_ext, load_api_key
from .workspace import data_dir, home_dir, move_source, project_root

PROVIDERS = {"google": gemini, "openai": openai_image}
SDKS = {"google": "google-genai", "openai": "openai"}

SUBCOMMANDS = {
    "generate": {"prompt": "generate.txt", "suffix": "_gen", "model": "flash",  # the google default
                 "help": "a new design from a source image and the prompt"},
    "upscale": {"prompt": "upscale.txt", "suffix": "_up", "model": "flash",
                "help": "detail and enlarge an existing image"},
}
PROMPTS_DIR = "prompts"
MIMES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
API_FORMAT = "img2texcelle-api"
API_VERSION = 3
SIZES = ["1K", "2K", "4K"]  # google; openai takes WxH
QUALITIES = list(openai_image.QUALITIES_25)
FIDELITIES = ["high", "low"]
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


def free_output(run_dir, name, ext):
    """(image, json) <name><ext> + <name>_api.json under run_dir, or the first
    free <name>_2, _3, ... (neither file may exist)."""
    i = 1
    while True:
        base = name if i == 1 else f"{name}_{i}"
        image, json_path = run_dir / (base + ext), run_dir / f"{base}_api.json"
        if not image.exists() and not json_path.exists():
            return image, json_path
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


def owner(name):
    """The provider a model name clearly belongs to (one of its short names or
    its id prefix), else None."""
    for provider, api in PROVIDERS.items():
        if name in api.MODELS or name.startswith(api.PREFIX):
            return provider
    return None


def only_for(flag, provider):
    raise SystemExit(f"ERROR: {flag} is for --provider {provider} only")


def check_google(size, quality, fidelity):
    """The flags --provider google does not take."""
    if quality:
        only_for("--quality", "openai")
    if fidelity:
        only_for("--fidelity", "openai")
    if size and size not in SIZES:
        raise SystemExit(f"ERROR: --size {size}: --provider google takes {'/'.join(SIZES)} "
                         f"(WxH is for --provider openai)")


def openai_settings(model_id, qualities, size, aspect, thinking, seed, quality, width, height):
    """(size, quality) to send to OpenAI after checking the flags it does not
    take: the size given, else the largest at --aspect or the input's ratio;
    the quality given, else the model's best. An id not in MODELS gets
    neither unless given, and its size is only checked for the WxH form."""
    if seed is not None:
        raise SystemExit("ERROR: --seed is for --provider google only (the OpenAI API has no seed)")
    if thinking:
        only_for("--thinking", "google")
    if size in SIZES:
        raise SystemExit(f"ERROR: --size {size} is for --provider google; OpenAI takes WxH, "
                         f"e.g. 1024x1536")
    if size and aspect:
        raise SystemExit("ERROR: --size and --aspect together: with --provider openai --aspect "
                         "only picks the size, give one of them")
    if qualities and quality and quality not in qualities:
        raise SystemExit(f"ERROR: --quality {quality}: {model_id} takes {', '.join(qualities)}")
    if size:
        openai_image.check_size(size, full=qualities is not None)
    elif qualities is None:
        if aspect:
            raise SystemExit(f"ERROR: --aspect only picks the size, and the size limits of "
                             f"{model_id} are unknown; give --size WxH")
    else:
        w, h = (int(v) for v in aspect.split(":")) if aspect else (width, height)
        size = openai_image.largest_size(w, h)
    if not quality and qualities:
        quality = openai_image.best_quality(qualities)
    return size, quality


def run(command, src, *, provider="google", prompt=None, model=None, size=None, aspect=None,
        thinking=None, seed=None, quality=None, fidelity=None, name=None, root=None,
        client=None):
    """One image call on image file `src`; writes <name>.<ext> and
    <name>_api.json into the input's folder (`home_dir`, the input is moved
    there if it is not inside yet) and returns (image path, json path, the JSON dict).
    `provider` is google or openai; `prompt` is the prompt file relative to
    prompts/ (default <command>.txt). `root` is the project root (prompts/,
    .env, data/); `client` replaces the real one (tests). Everything is
    checked before the call (only the chosen provider's key is read), and
    nothing is written unless an image comes back."""
    spec = SUBCOMMANDS[command]
    api = PROVIDERS[provider]
    root = Path(root) if root else project_root()
    run_dir, src = home_dir(src, data_dir(root))
    data = src.read_bytes()
    fmt, width, height = image_info(data)
    if fmt not in MIMES:
        raise SystemExit(f"ERROR: {src} is {fmt or 'not an image'}; the API takes "
                         f"{', '.join(MIMES)}")

    prompt_path, prompt_text = read_prompt(root, prompt or spec["prompt"])

    model_name = model or (spec["model"] if provider == "google" else openai_image.DEFAULT_MODEL)
    other = owner(model_name)
    if other and other != provider:
        raise SystemExit(f"ERROR: --model {model_name} is a model of --provider {other}; "
                         f"add --provider {other}")
    seed_source = None
    if provider == "google":
        check_google(size, quality, fidelity)
        model_id, max_size = gemini.resolve_model(model_name)
        size = size or max_size
        seed_source = "random" if seed is None else "user"
        if seed is None:
            seed = secrets.randbelow(INT32)
        config = gemini.build_config(size, aspect, seed, thinking)
    else:
        model_id, qualities = openai_image.resolve_model(model_name)
        size, quality = openai_settings(model_id, qualities, size, aspect, thinking, seed,
                                        quality, width, height)
    if client is None:
        client = api.make_client(load_api_key(root, api.KEY_VAR))

    settings = " ".join(v for v in (model_id, size, aspect) if v)
    for label, value in (("thinking", thinking), ("quality", quality), ("fidelity", fidelity)):
        if value:
            settings += f", {label} {value}"
    seed_text = f", seed {seed}" if seed is not None else ""
    print(f"calling {settings}{seed_text} ...", flush=True)
    created = datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.monotonic()
    if provider == "google":
        out, mime, text, usage = gemini.edit_image(client, model_id, data, MIMES[fmt],
                                                   prompt_text, config)
        reported = None
    else:
        out, mime, text, usage, reported = openai_image.edit_image(
            client, model_id, data, MIMES[fmt], prompt_text, size=size, quality=quality,
            fidelity=fidelity)
    seconds = time.monotonic() - t0

    src, moved = move_source(src, run_dir)  # first, so the free name never is the input's
    image, json_path = free_output(run_dir, name or src.stem + spec["suffix"],
                                   image_ext(out, mime))
    image.write_bytes(out)
    _, out_w, out_h = image_info(out)
    info = {
        "format": API_FORMAT,
        "version": API_VERSION,
        "provider": provider,
        "command": command,
        "model": model_id,
        "size": size,
        "aspect": aspect,
        "thinking": thinking,
        "quality": quality,
        "fidelity": fidelity,
        "seed": seed,
        "seed_source": seed_source,
        "prompt_file": shown(prompt_path, root),
        "prompt": prompt_text,
        "input": {"path": shown(src, root), "width": width, "height": height,
                  "sha256": hashlib.sha256(data).hexdigest()},
        "output": {"path": shown(image, root), "width": out_w, "height": out_h,
                   "sha256": hashlib.sha256(out).hexdigest(), "mime": mime},
        "model_text": text,
        "reported": reported,
        "usage": usage,
        "created": created,
        "seconds": round(seconds, 1),
        "sdk": f"{SDKS[provider]} {version(SDKS[provider])}",
    }
    json_path.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    print(f"{shown(image, Path.cwd())}  ({out_w}x{out_h}, {settings}{seed_text}, "
          f"{seconds:.0f} s)")
    if text:
        print(f"model: {text}")
    if moved:
        print(f"input moved to {shown(src, Path.cwd())}")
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


def size_arg(value):
    v = value.strip()
    if v.upper() in SIZES:
        return v.upper()
    m = re.fullmatch(r"(\d+)[xX](\d+)", v)
    if not m:
        raise argparse.ArgumentTypeError(f"{value!r} is not {'/'.join(SIZES)} or WxH like 1024x1536")
    return f"{int(m[1])}x{int(m[2])}"


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("src", help="input image (jpg/png/webp); moved into data/<name>/ "
                        "unless it is already in a folder under data/")
    common.add_argument("--provider", choices=list(PROVIDERS), default="google",
                        help="google (Gemini, the default) or openai (GPT Image); every flag "
                             "below that belongs to one provider says so, and giving it with the "
                             "other one is an error")
    common.add_argument("--prompt", metavar="FILE", default=None,
                        help="prompt file relative to prompts/, e.g. carpet/detail.txt; its whole "
                             "text is the prompt (default: <subcommand>.txt)")
    short = {p: ", ".join(f"{k} = {v[0]}" for k, v in api.MODELS.items())
             for p, api in PROVIDERS.items()}
    common.add_argument("--model", default=None,
                        help=f"google: {short['google']}; openai: {short['openai']}; or any full "
                             f"model id (default: flash for google, sunburst for openai); a model "
                             f"of the other provider is an error")
    common.add_argument("--size", type=size_arg, default=None,
                        help="google: 1K/2K/4K (default: the model's largest, 4K for pro/flash, "
                             "1K for lite). openai: WxH, both sides multiples of 16, at most 3840, "
                             "655360..8294400 px, 1:3..3:1 (default: the largest at the input's "
                             "ratio or --aspect, 2:3 -> 2352x3520). Not sent for an unknown model id")
    common.add_argument("--aspect", type=aspect_arg, default=None,
                        help="aspect ratio, e.g. 2:3. google: sent (Pro 4K: 3392x5056); default: "
                             "not sent, the output follows the input's ratio. openai: the default "
                             "size is the largest at this ratio instead of the input's (not with "
                             "--size)")
    common.add_argument("--thinking", choices=["minimal", "high"], default=None,
                        help="google only: thinking level (not sent unless given)")
    common.add_argument("--seed", type=seed_arg, default=None,
                        help="google only (the OpenAI API has no seed): seed (default: random); "
                             "always recorded in <name>_api.json, the same seed gives a very "
                             "close result")
    common.add_argument("--quality", choices=QUALITIES, default=None,
                        help="openai only: quality (default: the model's best, max for "
                             "sunburst/flare, high for gpt-image-2, which takes no xhigh/max; "
                             "not sent for an unknown model id)")
    common.add_argument("--fidelity", choices=FIDELITIES, default=None,
                        help="openai only: input fidelity, how closely the input is kept "
                             "(input_fidelity; not sent unless given)")
    common.add_argument("--name", type=name_arg, default=None,
                        help="output name: <name>.jpg (.png with openai) in the input's "
                             "folder (default: <input>_gen for generate, <input>_up for "
                             "upscale)")
    p = argparse.ArgumentParser(
        prog="python -m img2texcelle.gen",
        description="One image call to Google Gemini (Nano Banana) or OpenAI (GPT Image): "
                    "input image + prompt -> <name>.jpg (google) or .png (openai) + "
                    "<name>_api.json in the input's folder (data/<input>/ for an input not yet "
                    "in a folder under data/; it is moved there). Nothing is overwritten. The "
                    "key is read from GEMINI_API_KEY or OPENAI_API_KEY (only the chosen "
                    "provider's), from the environment or the project's .env.")
    sub = p.add_subparsers(dest="command", required=True)
    for cmd, spec in SUBCOMMANDS.items():
        sub.add_parser(cmd, parents=[common], help=spec["help"], description=spec["help"])
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        run(a.command, a.src, provider=a.provider, prompt=a.prompt, model=a.model, size=a.size,
            aspect=a.aspect, thinking=a.thinking, seed=a.seed, quality=a.quality,
            fidelity=a.fidelity, name=a.name)
    except GenerationError as e:
        raise SystemExit(f"ERROR: {e}")


if __name__ == "__main__":
    main()
