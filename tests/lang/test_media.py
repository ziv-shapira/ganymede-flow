"""`Image` and `Document` (docs/language.md, "Images and documents"): built-in types, the `image.` and
`document.` helpers, and how an agent is sent them."""
import base64
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow.budget import estimate_input_tokens  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.providers import MockProvider, to_openai_messages  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")

SOURCE = """
agent describe(photo: Image, note: Text) -> Text uses [fs.read("photos/**")] {
  "Describe {photo}. Note: {note}"
}
agent compare(pages: [Document]) -> Text { "Compare {pages}" }
agent loose(photo: Image) -> Text { "Look at {photo}" }

flow from_file(p: Text) -> Text grants [fs.read] { return describe(image.file(p), "n") }
flow from_input(photo: Image) -> Text grants [fs.read] { return describe(photo, "n") }
flow from_url(u: Text) -> Text { return loose(image.url(u)) }
flow no_read(p: Text) -> Text { return loose(image.file(p)) }
flow docs(a: Text, b: Text) -> Text {
  return compare([document.url(a), document.data("aGVsbG8=", "application/pdf")])
}
flow bad_data(x: Text) -> Image { return image.data(x, "image/png") }
"""


def project():
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    (d / "photos").mkdir()
    (d / "photos" / "cat.png").write_bytes(PNG)
    (d / "secret.png").write_bytes(PNG)
    return d


def codes(src: str) -> list:
    return sorted(x.code for x in check(parse(src)) if x.is_error)


# ---------- the checker ----------
def test_the_program_checks():
    assert codes(SOURCE) == []


def test_reading_its_own_files_is_a_use_of_fs_read():
    # `describe` has no tools, but reads the file of its Image parameter: no least-privilege warning (W001)
    assert "W001" not in [x.code for x in check(parse(SOURCE))]
    assert "W001" in [x.code for x in check(parse('agent f(n: Text) -> Text uses [fs.read] { "{n}" }'))]


def test_image_and_document_are_built_in_names():
    assert codes("type Image = { a: Text }") == ["E003"]


def test_helpers_take_text():
    assert codes("flow f(x: Int) -> Image { return image.file(x) }") == ["E012"]
    assert codes('flow f(x: Text) -> Document { return document.data(x) }') == ["E014"]


# ---------- what the model is sent ----------
def test_a_file_is_sent_as_an_image_block_before_the_prompt():
    mock = MockProvider({"describe": ["a cat"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        assert app.run("from_file", "photos/cat.png").value() == "a cat"
    (msg,) = mock.calls[0]["messages"]
    label, img, text = msg["content"]
    assert label == {"type": "text", "text": "`photo`:"}
    assert img["type"] == "image" and img["source"]["media_type"] == "image/png"
    assert base64.b64decode(img["source"]["data"]) == PNG
    assert text["text"] == "Describe (image `photo`, attached). Note: n"


def test_an_image_from_json_input():
    mock = MockProvider({"describe": ["ok"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        app.run("from_input", {"url": "https://example.com/cat.png"}).value()
    img = mock.calls[0]["messages"][0]["content"][1]
    assert img == {"type": "image", "source": {"type": "url", "url": "https://example.com/cat.png"}}


def test_a_list_of_documents_is_labelled_and_sent_in_order():
    mock = MockProvider({"compare": ["same"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        app.run("docs", "https://example.com/a.pdf", "b").value()
    label, first, second, text = mock.calls[0]["messages"][0]["content"]
    assert label["text"] == "`pages` (2 items, in order):"
    assert first["source"] == {"type": "url", "url": "https://example.com/a.pdf"}
    assert second["source"] == {"type": "base64", "media_type": "application/pdf", "data": "aGVsbG8="}
    assert text["text"] == "Compare (document `pages`, attached)"


# ---------- reading files needs fs.read ----------
def test_a_file_outside_the_agents_scope_is_refused():
    mock = MockProvider({"describe": ["x"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        run = app.run("from_file", "secret.png")
        with pytest.raises(Exception, match="outside its `fs.read` scope"):
            run.value()
    assert mock.calls == []


def test_an_agent_without_fs_read_cannot_be_given_a_path():
    mock = MockProvider({"loose": ["x"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        with pytest.raises(Exception, match="has no `fs.read` capability"):
            app.run("no_read", "photos/cat.png").value()


def test_a_url_needs_no_capability():
    mock = MockProvider({"loose": ["seen"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        assert app.run("from_url", "https://example.com/x.jpg").value() == "seen"


# ---------- values are checked ----------
@pytest.mark.parametrize("raw, why", [
    ({}, "exactly one of"),
    ({"path": "a.png", "url": "https://x"}, "exactly one of"),
    ({"data": "aGk="}, "needs a `media_type`"),
    ({"data": "aGk=", "media_type": "application/pdf"}, "not one an image can have"),
])
def test_bad_image_input_is_refused(raw, why):
    with ganymede_flow.load(project(), provider=MockProvider({})) as app:
        with pytest.raises(Exception, match=why):
            app.run("from_input", raw).value()


def test_image_data_that_is_not_base64_fails_the_run():
    with ganymede_flow.load(project(), provider=MockProvider({})) as app:
        with pytest.raises(Exception, match="not base64"):
            app.run("bad_data", "%%%").value()


# ---------- providers and budgets ----------
def test_openai_messages_carry_images_and_documents_as_parts():
    content = [{"type": "text", "text": "`p`:"},
               {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAA"}},
               {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "BBB"}},
               {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "hi"}},
               {"type": "text", "text": "Look"}]
    (sys_msg, user) = to_openai_messages("s", [{"role": "user", "content": content}])
    parts = user["content"]
    assert parts[1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}
    assert parts[2]["type"] == "file" and parts[2]["file"]["file_data"] == "data:application/pdf;base64,BBB"
    assert parts[3] == {"type": "text", "text": "hi"} and parts[4]["text"] == "Look"


def test_an_image_counts_as_a_fixed_number_of_tokens_not_its_base64():
    big = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 3_000_000}}
    n = estimate_input_tokens("", [{"role": "user", "content": [big, {"type": "text", "text": "hi"}]}])
    assert 1_600 <= n < 2_000
