"""The Gemini (Nano Banana) image API: the only module that talks to it.

`img2texcelle.gen` builds the prompt, names the output and writes the files;
this module turns (image bytes, prompt, settings) into the returned image.
The converter (cli, pipeline, split, assemble) never imports it, so it never
loads google-genai.

One call = one input image + text in, one image out. The API returns JPEG
only; the model may also return interim "thought" images, which are skipped.
The key comes from GEMINI_API_KEY or the project's .env (apicommon.load_api_key)
and is never written anywhere.
"""

from google import genai
from google.genai import errors, types

from .apicommon import GenerationError

# short name -> (model id, largest image size)
MODELS = {
    "pro": ("gemini-3-pro-image", "4K"),
    "banana": ("gemini-nano-banana-2.1", "4K"),
    "flash": ("gemini-3.1-flash-image", "4K"),
    "lite": ("gemini-3.1-flash-lite-image", "1K"),
}
KEY_VAR = "GEMINI_API_KEY"
PREFIX = "gemini-"  # a model id starting with this is a Gemini model
TIMEOUT_MS = 600_000  # Pro at 4K can take minutes
RETRY = dict(attempts=4, initial_delay=5, max_delay=60,
             http_status_codes=[429, 500, 502, 503, 504])


def resolve_model(name):
    """(model id, largest size) for a short name or a full model id; an id
    that is not in MODELS gets size None (then no size is sent unless given)."""
    if name in MODELS:
        return MODELS[name]
    for model_id, size in MODELS.values():
        if name == model_id:
            return model_id, size
    return name, None


def make_client(key):
    """A client with a long timeout and retries on 429 / 5xx."""
    return genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=TIMEOUT_MS, retry_options=types.HttpRetryOptions(**RETRY)))


def build_config(size, aspect, seed, thinking):
    """The request config: text + image out, the seed always, the image size /
    aspect ratio / thinking level only when given (no aspect ratio = the
    output follows the input's)."""
    fields = dict(response_modalities=["TEXT", "IMAGE"], seed=seed)
    image = {k: v for k, v in (("image_size", size), ("aspect_ratio", aspect)) if v}
    if image:
        fields["image_config"] = types.ImageConfig(**image)
    if thinking:
        fields["thinking_config"] = types.ThinkingConfig(thinking_level=thinking.upper())
    return types.GenerateContentConfig(**fields)


def _name(value):
    """An enum's name (FinishReason.STOP -> 'STOP'), a plain value as text."""
    return getattr(value, "value", value)


def edit_image(client, model, image_bytes, mime, prompt, config):
    """Send one image and the prompt; returns (image bytes, its mime type,
    model text, usage dict). Thought parts (interim images) are skipped and the last final image
    is taken; no image is a GenerationError naming the finish reason, the
    block reason and the model's text."""
    try:
        resp = client.models.generate_content(
            model=model,
            contents=[prompt, types.Part.from_bytes(data=image_bytes, mime_type=mime)],
            config=config)
    except errors.APIError as e:
        raise GenerationError(f"Gemini API error {e.code} {e.status or ''}: {e.message}") from e
    cand = resp.candidates[0] if resp.candidates else None
    parts = (cand.content.parts if cand and cand.content else None) or []
    final = [p for p in parts if not p.thought]
    images = [p.inline_data for p in final if p.inline_data and p.inline_data.data]
    text = "\n".join(p.text for p in final if p.text).strip()
    usage = resp.usage_metadata.model_dump(mode="json", exclude_none=True) \
        if resp.usage_metadata else {}
    if not images:
        why = [f"finish reason {_name(cand.finish_reason) if cand else None}"]
        fb = resp.prompt_feedback
        if fb and fb.block_reason:
            why.append(f"blocked: {_name(fb.block_reason)}"
                       + (f" ({fb.block_reason_message})" if fb.block_reason_message else ""))
        if cand and cand.finish_message:
            why.append(cand.finish_message)
        if text:
            why.append(f"model text: {text}")
        raise GenerationError("no image returned; " + "; ".join(why))
    return images[-1].data, images[-1].mime_type, text, usage

