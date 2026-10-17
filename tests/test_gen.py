"""img2texcelle.gen / gemini / openai_image: one call, one image, never on the
network (fake clients)."""

import base64
import io
import json
import subprocess
import sys

import httpx2
import openai
import pytest
from google.genai import errors, types
from openai.types import ImagesResponse
from PIL import Image

from img2texcelle import apicommon, gemini, openai_image
from img2texcelle.gen import main, run

KEY = "SECRET-KEY-123"


def jpeg_bytes(w=6, h=8, color=(120, 30, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
    return buf.getvalue()


def png_bytes(w=6, h=8, color=(120, 30, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def image_part(data, thought=None):
    return types.Part(inline_data=types.Blob(data=data, mime_type="image/jpeg"), thought=thought)


def reply(parts, finish="STOP"):
    """A real SDK response holding `parts` (so the field names are checked too)."""
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts),
                                    finish_reason=finish)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=560, candidates_token_count=2000, total_token_count=2560))


class FakeClient:
    """Stands in for genai.Client: records every generate_content call."""

    def __init__(self, resp):
        self.models = self
        self.resp = resp
        self.calls = []

    def generate_content(self, **kw):
        self.calls.append(kw)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


@pytest.fixture
def root(tmp_path):
    """A project root with the two default prompt files."""
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "generate.txt").write_text("Make a design.\n")
    (tmp_path / "prompts" / "upscale.txt").write_text("Upscale it.\n")
    return tmp_path


def make_src(path, fmt="PNG"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (4, 6), (10, 20, 30)).save(path, fmt)
    return path


def home_src(root):
    """An input already in its data/ folder, so a run does not move it."""
    return make_src(root / "data" / "design" / "design.png")


def ok_client(out=None):
    return FakeClient(reply([image_part(out or jpeg_bytes())]))


def test_output_names_never_overwrite(root):
    src = make_src(root / "in" / "design.png")
    out = jpeg_bytes()
    c = ok_client(out)
    image, js, info = run("generate", src, root=root, client=c)
    home = root / "data" / "design"
    assert image == home / "design_gen.jpg" and image.read_bytes() == out
    assert js == home / "design_gen_api.json"
    assert not src.exists() and (home / "design.png").is_file()  # the input is moved in
    assert info["input"] == {"path": "data/design/design.png", "width": 4, "height": 6,
                             "sha256": info["input"]["sha256"]}
    src = home / "design.png"
    assert run("generate", src, root=root, client=c)[0] == home / "design_gen_2.jpg"
    assert run("upscale", src, root=root, client=c)[0] == home / "design_up.jpg"
    assert run("upscale", src, name="foo", root=root, client=c)[0] == home / "foo.jpg"
    assert run("upscale", src, name="design", root=root, client=c)[0] == home / "design.jpg"
    part = make_src(home / "design_bl.png")  # already in a data folder: stays there
    assert run("upscale", part, root=root, client=c)[0] == home / "design_bl_up.jpg"
    assert src.is_file() and part.is_file()
    assert image.read_bytes() == out
    assert info["output"]["width"] == 6 and info["output"]["mime"] == "image/jpeg"
    assert info["usage"]["total_token_count"] == 2560


def test_prompt_file(root):
    src = home_src(root)
    (root / "prompts" / "carpet").mkdir()
    (root / "prompts" / "carpet" / "detail.txt").write_text("\nKeep the grid.\n\nMore detail.\n")
    c = ok_client()
    info = run("upscale", src, root=root, client=c)[2]           # default: prompts/upscale.txt
    assert c.calls[-1]["contents"][0] == "Upscale it."
    assert (info["prompt_file"], info["prompt"]) == ("prompts/upscale.txt", "Upscale it.")
    info = run("upscale", src, prompt="carpet/detail.txt", root=root, client=c)[2]
    assert c.calls[-1]["contents"][0] == "Keep the grid.\n\nMore detail."  # nothing added
    assert info["prompt_file"] == "prompts/carpet/detail.txt"
    assert info["prompt"] == "Keep the grid.\n\nMore detail."
    assert "template" not in info and "extra_prompt" not in info
    part = c.calls[-1]["contents"][1]
    assert part.inline_data.mime_type == "image/png" and part.inline_data.data == src.read_bytes()


def test_missing_or_empty_prompt_is_an_error_before_the_call(root):
    src = make_src(root / "design.png")
    c = ok_client()
    (root / "prompts" / "blank.txt").write_text("  \n")
    with pytest.raises(SystemExit, match="empty prompt: prompts/blank.txt"):
        run("generate", src, prompt="blank.txt", root=root, client=c)
    with pytest.raises(SystemExit, match=r"not found: prompts/nope.txt .*there: blank.txt, "
                                         r"generate.txt, upscale.txt"):
        run("generate", src, prompt="nope.txt", root=root, client=c)
    (root / "prompts" / "upscale.txt").unlink()  # the default file too
    with pytest.raises(SystemExit, match="not found: prompts/upscale.txt"):
        run("upscale", src, root=root, client=c)
    assert c.calls == [] and not (root / "data").exists()


def test_unsupported_input_is_an_error(root):
    src = make_src(root / "design.bmp", "BMP")
    with pytest.raises(SystemExit, match="BMP"):
        run("generate", src, root=root, client=ok_client())


def test_key_is_never_written(root, monkeypatch, capsys):
    src = home_src(root)
    c, seen = ok_client(), []
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr("img2texcelle.gen.project_root", lambda: root)
    monkeypatch.setattr(gemini, "make_client", lambda key: seen.append(key) or c)
    (root / "prompts" / "detail.txt").write_text("More detail.")
    main(["upscale", str(src), "--prompt", "detail.txt", "--seed", "42"])
    assert seen == [KEY]
    text = (root / "data" / "design" / "design_up_api.json").read_text()
    assert json.loads(text)["prompt_file"] == "prompts/detail.txt"
    out = capsys.readouterr().out
    assert KEY not in text and KEY not in out
    assert "design_up.jpg  (6x8, gemini-3.1-flash-image 4K, seed 42, " in out


def test_no_key_means_no_client(root, monkeypatch):
    src = make_src(root / "design.png")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("img2texcelle.gen.project_root", lambda: root)

    def no_network(key):
        raise AssertionError("no client without a key")
    monkeypatch.setattr(gemini, "make_client", no_network)
    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        main(["generate", str(src)])
    assert not (root / "data").exists()


def test_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match=r"GEMINI_API_KEY.*\.env"):
        apicommon.load_api_key(tmp_path, "GEMINI_API_KEY")
    (tmp_path / ".env").write_text("# my keys\n\nOTHER=1\nexport GEMINI_API_KEY=\"abc\"\n")
    assert apicommon.load_api_key(tmp_path, "GEMINI_API_KEY") == "abc"
    (tmp_path / ".env").write_text("GEMINI_API_KEY='def'\n")
    assert apicommon.load_api_key(tmp_path, "GEMINI_API_KEY") == "def"
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")  # the environment wins
    assert apicommon.load_api_key(tmp_path, "GEMINI_API_KEY") == "from-env"


def test_thought_parts_are_skipped():
    final = jpeg_bytes(color=(1, 2, 3))
    c = FakeClient(reply([image_part(jpeg_bytes(), thought=True),
                          types.Part(text="planning", thought=True),
                          types.Part(text="Here it is."),
                          image_part(final)]))
    data, mime, text, usage = gemini.edit_image(c, "m", b"x", "image/png", "p",
                                                gemini.build_config(None, None, 1, None))
    assert data == final and mime == "image/jpeg" and text == "Here it is."
    assert usage["prompt_token_count"] == 560


def test_no_image_is_an_error_and_writes_nothing(root, monkeypatch):
    src = make_src(root / "design.png")
    c = FakeClient(reply([types.Part(text="I can't draw that.")], finish="IMAGE_SAFETY"))
    with pytest.raises(apicommon.GenerationError, match="IMAGE_SAFETY.*I can't draw that"):
        run("generate", src, root=root, client=c)
    blocked = FakeClient(types.GenerateContentResponse(
        prompt_feedback=types.GenerateContentResponsePromptFeedback(
            block_reason="PROHIBITED_CONTENT")))
    with pytest.raises(apicommon.GenerationError, match="PROHIBITED_CONTENT"):
        run("generate", src, root=root, client=blocked)
    assert not (root / "data").exists()
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr("img2texcelle.gen.project_root", lambda: root)
    monkeypatch.setattr(gemini, "make_client", lambda key: c)
    with pytest.raises(SystemExit, match="ERROR: no image returned"):
        main(["generate", str(src)])


def test_api_error_becomes_generation_error(root):
    src = make_src(root / "design.png")
    err = errors.ClientError(429, {"error": {"code": 429, "message": "quota exceeded",
                                             "status": "RESOURCE_EXHAUSTED"}})
    with pytest.raises(apicommon.GenerationError, match="429.*quota exceeded"):
        run("generate", src, root=root, client=FakeClient(err))
    assert not (root / "data").exists()


def test_image_ext():
    assert apicommon.image_ext(jpeg_bytes()) == ".jpg"
    assert apicommon.image_ext(png_bytes(), "image/jpeg") == ".png"  # the bytes win
    assert apicommon.image_ext(b"RIFF....WEBP", "image/webp") == ".webp"
    assert apicommon.image_ext(b"????", "image/jpeg") == ".jpg"
    assert apicommon.image_ext(b"????") == ".bin"


def test_build_config_sends_only_what_is_given():
    cfg = gemini.build_config(None, None, 7, None)
    assert cfg.seed == 7 and cfg.response_modalities == ["TEXT", "IMAGE"]
    assert cfg.image_config is None and cfg.thinking_config is None
    cfg = gemini.build_config("4K", None, 7, None)
    assert cfg.image_config.image_size == "4K" and cfg.image_config.aspect_ratio is None
    cfg = gemini.build_config(None, "2:3", 7, "high")
    assert cfg.image_config.image_size is None and cfg.image_config.aspect_ratio == "2:3"
    assert cfg.thinking_config.thinking_level == types.ThinkingLevel.HIGH


def test_model_and_size_defaults(root):
    src = home_src(root)
    c = ok_client()

    def sent(**kw):
        info = run("upscale", src, root=root, client=c, **kw)[2]
        return c.calls[-1]["model"], c.calls[-1]["config"].image_config, info

    model, image, info = sent()
    assert model == "gemini-3.1-flash-image" and image.image_size == "4K" and info["size"] == "4K"
    assert info["provider"] == "google" and info["quality"] is None and info["reported"] is None
    assert sent(model="pro")[0] == "gemini-3-pro-image"
    assert sent(model="lite")[1].image_size == "1K"
    assert sent(model="flash", size="2K")[1].image_size == "2K"
    model, image, info = sent(model="some-new-image-model")
    assert model == "some-new-image-model" and image is None and info["size"] is None
    assert sent(aspect="2:3")[1].aspect_ratio == "2:3"


def test_resolve_model():
    assert gemini.resolve_model("pro") == ("gemini-3-pro-image", "4K")
    assert gemini.resolve_model("flash") == ("gemini-3.1-flash-image", "4K")
    assert gemini.resolve_model("lite") == ("gemini-3.1-flash-lite-image", "1K")
    assert gemini.resolve_model("gemini-3.1-flash-image") == ("gemini-3.1-flash-image", "4K")
    assert gemini.resolve_model("gemini-9-image") == ("gemini-9-image", None)


def test_seed_random_or_given(root):
    src = home_src(root)
    c = ok_client()
    _, js, info = run("generate", src, root=root, client=c)
    seed = c.calls[-1]["config"].seed
    assert 0 <= seed < 2 ** 31
    assert info["seed"] == seed and info["seed_source"] == "random"
    assert json.loads(js.read_text())["seed"] == seed
    _, js, info = run("generate", src, seed=42, root=root, client=c)
    assert c.calls[-1]["config"].seed == 42
    saved = json.loads(js.read_text())
    assert (saved["seed"], saved["seed_source"]) == (42, "user")
    assert saved["format"] == "img2texcelle-api" and saved["version"] == 3


def test_bad_arguments(tmp_path):
    for bad in (["upscale", "x.png", "--aspect", "tall"], ["upscale", "x.png", "--name", "a/b"],
                ["upscale", "x.png", "--seed", str(2 ** 31)], ["crop", "x.png"],
                ["upscale", "x.png", "--size", "3K"], ["upscale", "x.png", "--size", "big"],
                ["upscale", "x.png", "--provider", "bing"],
                ["upscale", "x.png", "--quality", "ultra"], ["upscale", "x.png", "--fidelity", "mid"]):
        with pytest.raises(SystemExit):
            main(bad)


def test_converter_does_not_load_the_sdk():
    code = ("import sys, img2texcelle.cli, img2texcelle.split, img2texcelle.assemble; "
            "print('google.genai' in sys.modules, 'openai' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False False"


# ---- OpenAI ----

class FakeOpenAI:
    """Stands in for openai.OpenAI: records every images.edit call."""

    def __init__(self, resp):
        self.images = self
        self.resp = resp
        self.calls = []

    def edit(self, **kw):
        self.calls.append(kw)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


def openai_reply(data=None, **reported):
    """A real SDK response holding one b64 image (so the field names are checked too)."""
    items = [] if data is False else [{"b64_json": base64.b64encode(data or png_bytes()).decode()}]
    return ImagesResponse.model_validate({
        "created": 1, "data": items, "output_format": "png",
        "size": reported.get("size", "1024x1536"), "quality": reported.get("quality", "low"),
        "usage": {"input_tokens": 300, "output_tokens": 4000, "total_tokens": 4300,
                  "input_tokens_details": {"image_tokens": 250, "text_tokens": 50}}})


def ok_openai(out=None):
    return FakeOpenAI(openai_reply(out))


def run_openai(root, src, c, **kw):
    return run("upscale", src, provider="openai", root=root, client=c, **kw)


def test_openai_defaults(root, capsys):
    src = home_src(root)  # 4x6 = 2:3
    out = png_bytes(color=(9, 9, 9))
    c = ok_openai(out)
    image, js, info = run_openai(root, src, c)
    kw = c.calls[-1]
    assert kw["model"] == "gpt-image-2.5-sunburst" and kw["quality"] == "max"
    assert kw["size"] == "2352x3520" and kw["output_format"] == "png" and kw["n"] == 1
    assert "input_fidelity" not in kw and "seed" not in kw
    assert kw["image"] == ("input.png", src.read_bytes(), "image/png")
    assert kw["prompt"] == "Upscale it."
    assert image == root / "data" / "design" / "design_up.png" and image.read_bytes() == out
    saved = json.loads(js.read_text())
    assert saved == info and saved["version"] == 3 and saved["provider"] == "openai"
    assert (saved["model"], saved["size"], saved["quality"], saved["fidelity"]) == \
        ("gpt-image-2.5-sunburst", "2352x3520", "max", None)
    assert saved["seed"] is None and saved["seed_source"] is None and saved["thinking"] is None
    assert saved["model_text"] == "" and saved["output"]["mime"] == "image/png"
    assert saved["reported"] == {"size": "1024x1536", "quality": "low", "output_format": "png",
                                 "request_id": None}
    assert saved["usage"]["total_tokens"] == 4300
    assert saved["usage"]["input_tokens_details"]["image_tokens"] == 250
    assert saved["sdk"].startswith("openai ")
    out = capsys.readouterr().out
    assert "calling gpt-image-2.5-sunburst 2352x3520, quality max ..." in out
    assert "design_up.png  (6x8, gpt-image-2.5-sunburst 2352x3520, quality max, " in out
    assert "seed" not in out


def test_openai_models_quality_fidelity_aspect(root):
    src = home_src(root)
    c = ok_openai()
    run_openai(root, src, c, model="2")
    assert (c.calls[-1]["model"], c.calls[-1]["quality"]) == ("gpt-image-2", "high")
    run_openai(root, src, c, model="flare", quality="low", fidelity="high")
    kw = c.calls[-1]
    assert (kw["model"], kw["quality"], kw["input_fidelity"]) == \
        ("gpt-image-2.5-flare", "low", "high")
    run_openai(root, src, c, model="gpt-image-2", quality="auto")
    assert c.calls[-1]["quality"] == "auto"
    run_openai(root, src, c, aspect="3:2")
    assert c.calls[-1]["size"] == "3520x2352"
    run_openai(root, src, c, size="1024x1536")
    assert c.calls[-1]["size"] == "1024x1536"
    info = run_openai(root, src, c, model="gpt-image-9")[2]  # unknown id: nothing guessed
    kw = c.calls[-1]
    assert kw["model"] == "gpt-image-9" and "quality" not in kw and "size" not in kw
    assert info["size"] is None and info["quality"] is None
    run_openai(root, src, c, model="gpt-image-9", size="5000x16", quality="xhigh")
    assert (c.calls[-1]["size"], c.calls[-1]["quality"]) == ("5000x16", "xhigh")  # only WxH checked


@pytest.mark.parametrize("provider, kw, message", [
    ("google", dict(quality="max"), "--quality is for --provider openai"),
    ("google", dict(fidelity="high"), "--fidelity is for --provider openai"),
    ("google", dict(size="1024x1536"), "google takes 1K/2K/4K"),
    ("google", dict(model="gpt-image-2"), "model of --provider openai; add --provider openai"),
    ("google", dict(model="sunburst"), "add --provider openai"),
    ("google", dict(model="2"), "add --provider openai"),
    ("openai", dict(seed=1), "--seed is for --provider google"),
    ("openai", dict(thinking="high"), "--thinking is for --provider google"),
    ("openai", dict(size="4K"), "--size 4K is for --provider google"),
    ("openai", dict(size="1024x1536", aspect="2:3"), "--size and --aspect together"),
    ("openai", dict(model="pro"), "model of --provider google; add --provider google"),
    ("openai", dict(model="gemini-3-pro-image"), "add --provider google"),
    ("openai", dict(model="2", quality="max"), "gpt-image-2 takes low, medium, high, auto"),
    ("openai", dict(model="2", quality="xhigh"), "gpt-image-2 takes"),
    ("openai", dict(model="gpt-image-9", aspect="2:3"), "size limits of gpt-image-9 are unknown"),
    ("openai", dict(size="1000x1500"), "multiples of 16"),
    ("openai", dict(aspect="1:4"), "outside 1:3..3:1"),
])
def test_flag_of_the_other_provider_is_an_error_before_the_call(root, provider, kw, message):
    src = make_src(root / "design.png")
    c = ok_openai() if provider == "openai" else ok_client()
    with pytest.raises(SystemExit, match=message):
        run("upscale", src, provider=provider, root=root, client=c, **kw)
    assert c.calls == [] and not (root / "data").exists()


def test_check_size():
    for good in ("1024x1536", "2304x3600", "3840x2160", "1280x3840", "1024x640"):
        assert openai_image.check_size(good) == tuple(map(int, good.split("x")))
    for bad, why in (("1000x1504", "multiples of 16"), ("4000x1600", "at most 3840"),
                     ("3840x2176", "8,355,840 px is outside"), ("800x800", "640,000 px is outside"),
                     ("1024x4000", "1:3..3:1"), ("big", "not WxH")):
        with pytest.raises(SystemExit, match=why):
            openai_image.check_size(bad)
    assert openai_image.check_size("5000x16", full=False) == (5000, 16)
    with pytest.raises(SystemExit, match="not WxH"):
        openai_image.check_size("4K", full=False)


def test_largest_size():
    assert openai_image.largest_size(2, 3) == "2352x3520"
    assert openai_image.largest_size(1697, 2624) == "2304x3568"  # the carpet_1_2 quarter
    assert openai_image.largest_size(3, 2) == "3520x2352"        # the transpose
    assert openai_image.largest_size(1, 1) == "2880x2880"
    assert openai_image.largest_size(1, 3) == "1280x3840"
    for w, h in ((2, 3), (1697, 2624), (3, 2), (1, 1), (1, 3), (3, 1), (5, 7)):
        openai_image.check_size(openai_image.largest_size(w, h))  # always allowed
    with pytest.raises(SystemExit, match="ratio 1:4 is outside"):
        openai_image.largest_size(1, 4)


def test_openai_resolve_model():
    assert openai_image.resolve_model("sunburst")[0] == "gpt-image-2.5-sunburst"
    assert openai_image.resolve_model("gpt-image-2.5-flare")[0] == "gpt-image-2.5-flare"
    assert openai_image.resolve_model("gpt-image-1") == ("gpt-image-1", None)
    assert openai_image.best_quality(openai_image.MODELS["flare"][1]) == "max"
    assert openai_image.best_quality(openai_image.MODELS["2"][1]) == "high"


def test_openai_key_only_its_own_and_never_written(root, monkeypatch, capsys):
    src = home_src(root)
    c, seen = ok_openai(), []
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr("img2texcelle.gen.project_root", lambda: root)
    monkeypatch.setattr(openai_image, "make_client", lambda key: seen.append(key) or c)
    monkeypatch.setattr(gemini, "make_client", lambda key: pytest.fail("no Gemini client"))
    main(["upscale", str(src), "--provider", "openai", "--size", "1024X1536"])
    assert seen == [KEY] and c.calls[-1]["size"] == "1024x1536"
    text = (root / "data" / "design" / "design_up_api.json").read_text()
    out = capsys.readouterr().out
    assert KEY not in text and KEY not in out
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("GEMINI_API_KEY", KEY)  # the other provider's key is not taken
    with pytest.raises(SystemExit, match="OPENAI_API_KEY"):
        main(["upscale", str(src), "--provider", "openai"])
    assert len(seen) == 1


def test_openai_no_image_or_api_error_writes_nothing(root, monkeypatch):
    src = make_src(root / "design.png")
    with pytest.raises(apicommon.GenerationError, match="no image returned"):
        run_openai(root, src, FakeOpenAI(openai_reply(False)))
    req = httpx2.Request("POST", "https://api.openai.com/v1/images/edits")
    err = openai.BadRequestError(
        "Error code: 400", response=httpx2.Response(400, request=req),
        body={"message": "Rejected by the safety system.", "type": "image_generation_user_error",
              "param": None, "code": "moderation_blocked", "safety_violations": ["violence"]})
    with pytest.raises(apicommon.GenerationError,
                       match=r"OpenAI API error 400 moderation_blocked: Rejected by the safety "
                             r"system\.; safety_violations: \['violence'\]"):
        run_openai(root, src, FakeOpenAI(err))
    with pytest.raises(apicommon.GenerationError, match="OpenAI API error: Connection error"):
        run_openai(root, src, FakeOpenAI(openai.APIConnectionError(request=req)))
    assert not (root / "data").exists()
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr("img2texcelle.gen.project_root", lambda: root)
    monkeypatch.setattr(openai_image, "make_client", lambda key: FakeOpenAI(err))
    with pytest.raises(SystemExit, match="ERROR: OpenAI API error 400"):
        main(["upscale", str(src), "--provider", "openai"])
    assert not (root / "data").exists()
