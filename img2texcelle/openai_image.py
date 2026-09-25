"""The OpenAI GPT Image API: the only module that talks to it.

`img2texcelle.gen` builds the prompt, names the output and writes the files;
this module turns (image bytes, prompt, settings) into the returned image.
The converter (cli, pipeline, split, assemble) never imports it, so it never
loads openai.

One call = one input image + text in (images.edit), one PNG out. The API has
no seed and returns no text. The size is WxH within the limits below. The key
comes from OPENAI_API_KEY or the project's .env (apicommon.load_api_key) and
is never written anywhere.
"""

import base64
import re

from openai import APIError, OpenAI

from .apicommon import GenerationError, image_ext

QUALITIES_25 = ("low", "medium", "high", "xhigh", "max", "auto")
# short name -> (model id, the qualities it takes, the best last before auto)
MODELS = {
    "sunburst": ("gpt-image-2.5-sunburst", QUALITIES_25),
    "flare": ("gpt-image-2.5-flare", QUALITIES_25),
    "2": ("gpt-image-2", ("low", "medium", "high", "auto")),
}
DEFAULT_MODEL = "sunburst"
KEY_VAR = "OPENAI_API_KEY"
PREFIX = "gpt-image-"  # a model id starting with this is an OpenAI model
# size rules of the models in MODELS: WxH, both sides multiples of STEP
MAX_PX = 8_294_400  # 3840 x 2160
MIN_PX = 655_360    # 1024 x 640
MAX_EDGE = 3840
STEP = 16
MAX_RATIO = 3       # long side / short side
TIMEOUT_S = 600     # the best quality at the largest size can take minutes
MAX_RETRIES = 3     # the SDK retries 408 / 409 / 429 / 5xx and lost connections


def resolve_model(name):
    """(model id, its qualities) for a short name or a full model id; an id
    that is not in MODELS gets None (then no quality or size is sent unless
    given, and a given size is only checked for the WxH form)."""
    if name in MODELS:
        return MODELS[name]
    for model_id, qualities in MODELS.values():
        if name == model_id:
            return model_id, qualities
    return name, None


def best_quality(qualities):
    """The highest quality a model takes (the last one before auto)."""
    return [q for q in qualities if q != "auto"][-1]


def check_size(size, full=True):
    """(w, h) of a WxH size; `full` also applies the limits of the models in
    MODELS. A size that breaks them is an error naming every broken rule."""
    m = re.fullmatch(r"(\d+)x(\d+)", size)
    if not m:
        raise SystemExit(f"ERROR: size {size!r} is not WxH, e.g. 1024x1536")
    w, h = int(m[1]), int(m[2])
    if full:
        why = []
        if w % STEP or h % STEP:
            why.append(f"both sides must be multiples of {STEP}")
        if max(w, h) > MAX_EDGE:
            why.append(f"the longer side is at most {MAX_EDGE}")
        if not MIN_PX <= w * h <= MAX_PX:
            why.append(f"{w * h:,} px is outside {MIN_PX:,}..{MAX_PX:,}")
        if max(w, h) > MAX_RATIO * min(w, h):
            why.append(f"the ratio must lie within 1:{MAX_RATIO}..{MAX_RATIO}:1")
        if why:
            raise SystemExit(f"ERROR: size {size} is not allowed: {'; '.join(why)}")
    return w, h


def largest_size(w, h):
    """The largest allowed size at the ratio w:h, as WxH: the long side goes
    down from MAX_EDGE in STEP steps, the short side follows the ratio rounded
    to STEP, and the first pair within the limits is taken (2:3 -> 2352x3520).
    A ratio outside 1:3..3:1 is an error."""
    if max(w, h) > MAX_RATIO * min(w, h):
        raise SystemExit(f"ERROR: ratio {w}:{h} is outside 1:{MAX_RATIO}..{MAX_RATIO}:1, "
                         f"which the OpenAI models take")
    r = max(w, h) / min(w, h)
    for long in range(MAX_EDGE, 0, -STEP):
        short = int(long / r / STEP + 0.5) * STEP
        if long * short <= MAX_PX and long <= MAX_RATIO * short:
            return f"{long}x{short}" if w > h else f"{short}x{long}"


def make_client(key):
    """A client with a long timeout and the SDK's retries."""
    return OpenAI(api_key=key, timeout=TIMEOUT_S, max_retries=MAX_RETRIES)


def describe_error(e):
    """'OpenAI API error <status> <code>: <message>' plus any further fields
    of the error body (the categories of a moderation block)."""
    body = e.body if isinstance(e.body, dict) else {}
    head = " ".join(str(v) for v in (getattr(e, "status_code", None), e.code) if v)
    text = f"OpenAI API error{' ' + head if head else ''}: {body.get('message') or e.message}"
    for k, v in body.items():
        if k not in ("message", "code", "type", "param") and v not in (None, "", [], {}):
            text += f"; {k}: {v}"
    return text


def edit_image(client, model, image_bytes, mime, prompt, *, size=None, quality=None,
               fidelity=None):
    """Send one image and the prompt; returns (PNG bytes, 'image/png', model
    text (always empty), usage dict, reported dict: the size / quality /
    format the API says it made and the request id). Size, quality and input
    fidelity are sent only when given. An API error or an answer without an
    image is a GenerationError."""
    optional = {k: v for k, v in (("size", size), ("quality", quality),
                                  ("input_fidelity", fidelity)) if v}
    try:
        resp = client.images.edit(
            model=model, image=("input" + image_ext(image_bytes, mime), image_bytes, mime),
            prompt=prompt, output_format="png", n=1, **optional)
    except APIError as e:
        raise GenerationError(describe_error(e)) from e
    images = [d.b64_json for d in resp.data or [] if d.b64_json]
    if not images:
        raise GenerationError("no image returned (the answer holds no image data)")
    usage = resp.usage.model_dump(mode="json", exclude_none=True) if resp.usage else {}
    reported = {"size": resp.size, "quality": resp.quality, "output_format": resp.output_format,
                "request_id": getattr(resp, "_request_id", None)}
    return base64.b64decode(images[0]), "image/png", "", usage, reported
