"""img2texcelle.gen / gemini: one call, one image, never on the network (a fake client)."""

import io
import json
import subprocess
import sys

import pytest
from google.genai import errors, types
from PIL import Image

from img2texcelle import gemini
from img2texcelle.gen import main, run

KEY = "SECRET-KEY-123"


def jpeg_bytes(w=6, h=8, color=(120, 30, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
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


def ok_client(out=None):
    return FakeClient(reply([image_part(out or jpeg_bytes())]))


def test_output_names_never_overwrite(root):
    src = make_src(root / "in" / "design.png")
    out = jpeg_bytes()
    c = ok_client(out)
    image, js, info = run("generate", src, root=root, client=c)
    assert image == root / "data" / "design" / "design.jpg" and image.read_bytes() == out
    assert js == root / "data" / "design" / "design_api.json"
    assert run("generate", src, root=root, client=c)[0] == \
        root / "data" / "design_2" / "design_2.jpg"
    assert run("upscale", src, root=root, client=c)[0] == \
        root / "data" / "design_up" / "design_up.jpg"
    assert run("upscale", src, name="foo", root=root, client=c)[0] == \
        root / "data" / "foo" / "foo.jpg"
    assert src.is_file()  # the input is not moved
    assert image.read_bytes() == out
    assert info["input"] == {"path": "in/design.png", "width": 4, "height": 6,
                             "sha256": info["input"]["sha256"]}
    assert info["output"]["width"] == 6 and info["output"]["mime"] == "image/jpeg"
    assert info["usage"]["total_token_count"] == 2560


def test_prompt_file(root):
    src = make_src(root / "design.png")
    (root / "prompts" / "fom").mkdir()
    (root / "prompts" / "fom" / "detail.txt").write_text("\nKeep the grid.\n\nMore detail.\n")
    c = ok_client()
    info = run("upscale", src, root=root, client=c)[2]           # default: prompts/upscale.txt
    assert c.calls[-1]["contents"][0] == "Upscale it."
    assert (info["prompt_file"], info["prompt"]) == ("prompts/upscale.txt", "Upscale it.")
    info = run("upscale", src, prompt="fom/detail.txt", root=root, client=c)[2]
    assert c.calls[-1]["contents"][0] == "Keep the grid.\n\nMore detail."  # nothing added
    assert info["prompt_file"] == "prompts/fom/detail.txt"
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
    src = make_src(root / "design.png")
    c, seen = ok_client(), []
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr("img2texcelle.gen.project_root", lambda: root)
    monkeypatch.setattr(gemini, "make_client", lambda key: seen.append(key) or c)
    (root / "prompts" / "detail.txt").write_text("More detail.")
    main(["upscale", str(src), "--prompt", "detail.txt", "--seed", "42"])
    assert seen == [KEY]
    text = (root / "data" / "design_up" / "design_up_api.json").read_text()
    assert json.loads(text)["prompt_file"] == "prompts/detail.txt"
    out = capsys.readouterr().out
    assert KEY not in text and KEY not in out
    assert "design_up.jpg  (6x8, gemini-3-pro-image 4K, seed 42, " in out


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
    with pytest.raises(SystemExit, match=r"\.env"):
        gemini.load_api_key(tmp_path)
    (tmp_path / ".env").write_text("# my keys\n\nOTHER=1\nexport GEMINI_API_KEY=\"abc\"\n")
    assert gemini.load_api_key(tmp_path) == "abc"
    (tmp_path / ".env").write_text("GEMINI_API_KEY='def'\n")
    assert gemini.load_api_key(tmp_path) == "def"
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")  # the environment wins
    assert gemini.load_api_key(tmp_path) == "from-env"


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
    with pytest.raises(gemini.GenerationError, match="IMAGE_SAFETY.*I can't draw that"):
        run("generate", src, root=root, client=c)
    blocked = FakeClient(types.GenerateContentResponse(
        prompt_feedback=types.GenerateContentResponsePromptFeedback(
            block_reason="PROHIBITED_CONTENT")))
    with pytest.raises(gemini.GenerationError, match="PROHIBITED_CONTENT"):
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
    with pytest.raises(gemini.GenerationError, match="429.*quota exceeded"):
        run("generate", src, root=root, client=FakeClient(err))
    assert not (root / "data").exists()


def test_image_ext():
    assert gemini.image_ext(jpeg_bytes()) == ".jpg"
    png = io.BytesIO()
    Image.new("RGB", (2, 2)).save(png, "PNG")
    assert gemini.image_ext(png.getvalue(), "image/jpeg") == ".png"  # the bytes win
    assert gemini.image_ext(b"RIFF....WEBP", "image/webp") == ".webp"
    assert gemini.image_ext(b"????", "image/jpeg") == ".jpg"
    assert gemini.image_ext(b"????") == ".bin"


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
    src = make_src(root / "design.png")
    c = ok_client()

    def sent(**kw):
        info = run("upscale", src, root=root, client=c, **kw)[2]
        return c.calls[-1]["model"], c.calls[-1]["config"].image_config, info

    model, image, info = sent()
    assert model == "gemini-3-pro-image" and image.image_size == "4K" and info["size"] == "4K"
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
    src = make_src(root / "design.png")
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
    assert saved["format"] == "img2texcelle-api" and saved["version"] == 2


def test_bad_arguments(tmp_path):
    for bad in (["upscale", "x.png", "--aspect", "tall"], ["upscale", "x.png", "--name", "a/b"],
                ["upscale", "x.png", "--seed", str(2 ** 31)], ["crop", "x.png"]):
        with pytest.raises(SystemExit):
            main(bad)


def test_converter_does_not_load_the_sdk():
    code = ("import sys, img2texcelle.cli, img2texcelle.split, img2texcelle.assemble; "
            "print('google.genai' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
