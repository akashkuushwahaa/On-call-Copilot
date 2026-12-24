import pytest

from finetune.train import clear_ggufs, place_gguf, render, split


class Tokenizer:
    """Stands in for Qwen3: emits an empty think block when thinking is off."""

    def apply_chat_template(self, messages, **kwargs):
        self.kwargs = kwargs
        text = ""
        for m in messages:
            think = "<think>\n\n</think>\n\n" if m["role"] == "assistant" else ""
            text += f"<|im_start|>{m['role']}\n{think}{m['content']}<|im_end|>\n"
        if kwargs["add_generation_prompt"]:
            text += "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        return text


def test_render_disables_thinking():
    example = {"messages": [{"role": r, "content": r[0]} for r in ("system", "user", "assistant")]}
    tokenizer = Tokenizer()
    full = render(example, tokenizer)
    assert tokenizer.kwargs == {"tokenize": False, "add_generation_prompt": False, "enable_thinking": False}
    prompt = render({"messages": example["messages"][:2]}, tokenizer)
    assert tokenizer.kwargs == {"tokenize": False, "add_generation_prompt": True, "enable_thinking": False}
    assert "<think>" not in full + prompt
    # training and decoding share the prompt, so the completion is exactly what follows it
    assert full == prompt + "a<|im_end|>\n"


def test_split_refuses_a_template_that_breaks_the_prompt_prefix():
    class Shifted(Tokenizer):  # the prompt is no longer a prefix of the full render
        def apply_chat_template(self, messages, **kwargs):
            return ("" if kwargs["add_generation_prompt"] else "<bos>") + super().apply_chat_template(messages, **kwargs)

    example = {"messages": [{"role": r, "content": r[0]} for r in ("system", "user", "assistant")]}
    assert split(example, Tokenizer())["completion"] == "a<|im_end|>"
    with pytest.raises(AssertionError, match="chat template"):
        split(example, Shifted())


def test_export_never_reuses_a_stale_gguf(tmp_path):
    out = tmp_path / "qwen3"
    for path in (out / "gguf" / "old.Q4_K_M.gguf", out / "x_gguf" / "new.Q4_K_M.gguf"):
        path.parent.mkdir(parents=True)
    (out / "gguf" / "old.Q4_K_M.gguf").write_text("old")
    clear_ggufs(out)
    with pytest.raises(SystemExit):  # the export wrote nothing
        place_gguf(out)
    (out / "x_gguf" / "new.Q4_K_M.gguf").write_text("new")
    placed = place_gguf(out)
    assert list(out.rglob("*.gguf")) == [placed] == [out / "gguf" / "qwen3.Q4_K_M.gguf"]
    assert placed.read_text() == "new"
    (out / "x_gguf" / "other.Q4_K_M.gguf").write_text("?")
    with pytest.raises(SystemExit):  # two candidates: refuse to guess
        place_gguf(out)
