from finetune.train import render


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
