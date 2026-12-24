"""QLoRA fine-tune of the triage classifier, exported as GGUF for Ollama. Run in WSL, see finetune/README.md."""

import argparse
import json
from pathlib import Path

HERE = Path(__file__).parent

# Same prompt layout as training: no think block. Ollama's Go template, not Jinja.
MODELFILE = '''FROM ./{gguf}
TEMPLATE """{{{{- range .Messages }}}}<|im_start|>{{{{ .Role }}}}
{{{{ .Content }}}}<|im_end|>
{{{{ end }}}}<|im_start|>assistant
"""
PARAMETER stop <|im_end|>
PARAMETER temperature 0
'''


def render(example: dict, tokenizer) -> str:
    """Chat text with thinking off. Without an assistant turn it ends at the generation prompt."""
    messages = example["messages"]
    text = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=messages[-1]["role"] != "assistant",
        enable_thinking=False,
    )
    # Qwen3 writes an empty think block even with thinking off; the Ollama template above has none.
    return text.replace("<think>\n\n</think>\n\n", "")


def split(example: dict, tokenizer) -> dict:
    """trl's prompt-completion format, which computes the loss on the completion only."""
    prompt = render({"messages": example["messages"][:-1]}, tokenizer)
    full = render(example, tokenizer)
    assert full.startswith(prompt), "chat template mismatch: the full render does not start with the prompt"
    # strip the newline so the completion ends in EOS and trl does not append a second one
    return {"prompt": prompt, "completion": full.removeprefix(prompt).rstrip("\n")}


def category(output: str) -> str | None:
    try:
        return json.loads(output)["category"]
    except (ValueError, KeyError, TypeError):
        return None


def load(name: str) -> list[dict]:
    path = HERE / "data" / f"{name}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def clear_ggufs(out: Path) -> None:
    """Drop earlier exports, so only the GGUF of this run can be picked up."""
    for path in out.rglob("*Q4_K_M.gguf"):
        path.unlink()


def place_gguf(out: Path) -> Path:
    """Move the one exported GGUF to out/gguf/. Unsloth picks the folder and the file name."""
    found = list(out.rglob("*Q4_K_M.gguf"))
    if len(found) != 1:
        raise SystemExit(f"expected one Q4_K_M GGUF under {out}, found {len(found)}: {found}")
    gguf = out / "gguf" / f"{out.name}.Q4_K_M.gguf"
    gguf.parent.mkdir(exist_ok=True)
    return found[0].replace(gguf)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="e.g. unsloth/Qwen3-0.6B")
    parser.add_argument("--name", required=True, help="output folder under finetune/outputs/")
    parser.add_argument("--epochs", type=float, default=3)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--r", type=int, default=16)
    parser.add_argument("--max-seq", type=int, default=1024)
    parser.add_argument("--batch", type=int, default=8)
    args = parser.parse_args()
    train, val = load("train"), load("val")

    # GPU-only dependencies (finetune/requirements.txt). Unsloth must be imported first: it patches trl.
    # isort: off
    from unsloth import FastLanguageModel

    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer
    # isort: on

    out = HERE / "outputs" / args.name
    model, tokenizer = FastLanguageModel.from_pretrained(args.base, max_seq_length=args.max_seq, load_in_4bit=True)
    model = FastLanguageModel.get_peft_model(
        model,
        r=args.r,
        lora_alpha=args.r,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )
    SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=Dataset.from_list([split(e, tokenizer) for e in train]),
        args=SFTConfig(
            output_dir=str(out / "checkpoints"),
            num_train_epochs=args.epochs,
            learning_rate=args.lr,
            per_device_train_batch_size=args.batch,
            max_length=args.max_seq,
            completion_only_loss=True,
            logging_steps=10,
            save_strategy="no",
            report_to="none",
        ),
    ).train()

    FastLanguageModel.for_inference(model)
    correct = 0
    for example in val:
        prompt = render({"messages": example["messages"][:-1]}, tokenizer)
        inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(model.device)
        ids = model.generate(**inputs, max_new_tokens=32, do_sample=False)
        output = tokenizer.decode(ids[0, inputs["input_ids"].shape[1] :], skip_special_tokens=True)
        correct += category(output) == category(example["messages"][-1]["content"])
    metrics = {"val_accuracy": correct / len(val), "n": len(val)}
    (out / "val_metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    print(metrics)

    clear_ggufs(out)
    model.save_pretrained_gguf(str(out / "merged"), tokenizer, quantization_method="q4_k_m")
    gguf = place_gguf(out)
    (gguf.parent / "Modelfile").write_text(MODELFILE.format(gguf=gguf.name), encoding="utf-8", newline="\n")
    print(f"export: {gguf}")


if __name__ == "__main__":
    main()
