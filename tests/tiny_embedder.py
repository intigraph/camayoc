"""An embedding model for tests: one small table of word vectors, written here as ONNX. Nothing to download.

Words of one list in ``MEANINGS`` get the same vector, so a search by meaning finds a text that shares no word
with the question. Every other word is unknown and adds a little of its own direction.
"""
import json
import struct
from pathlib import Path


def _field(number: int, value) -> bytes:
    """One protobuf field: a number or a block of bytes."""
    def varint(n):
        out = b""
        while n > 127:
            out, n = out + bytes([n & 127 | 128]), n >> 7
        return out + bytes([n])

    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def _tensor_info(name: str, kind: int, shape) -> bytes:
    dims = b"".join(_field(1, _field(1 if isinstance(size, int) else 2, size)) for size in shape)
    return _field(1, name) + _field(2, _field(1, _field(1, kind) + _field(2, dims)))


def configure(home: Path, meanings: list[list[str]]) -> str:
    """Write the model and its tokenizer below ``home`` and return the Quipu configuration for them."""
    size = len(meanings) + 1
    vocabulary, rows = {"[UNK]": 0}, [[0.0] * (size - 1) + [0.2]]
    for axis, words in enumerate(meanings):
        for word in words:
            vocabulary[word] = len(rows)
            rows.append([float(i == axis) for i in range(size)])
    table = (_field(1, len(rows)) + _field(1, size) + _field(2, 1) + _field(8, "table")
             + _field(9, b"".join(struct.pack(f"<{size}f", *row) for row in rows)))
    node = _field(1, "table") + _field(1, "input_ids") + _field(2, "last_hidden_state") + _field(4, "Gather")
    graph = _field(1, node) + _field(2, "tiny") + _field(5, table)
    for name in ("input_ids", "attention_mask", "token_type_ids"):
        graph += _field(11, _tensor_info(name, 7, ("batch", "words")))
    graph += _field(12, _tensor_info("last_hidden_state", 1, ("batch", "words", size)))
    model, tokenizer = home / "tiny.onnx", home / "tiny.json"
    model.write_bytes(_field(1, 8) + _field(7, graph) + _field(8, _field(1, "") + _field(2, 13)))
    tokenizer.write_text(json.dumps({
        "version": "1.0", "added_tokens": [], "normalizer": {"type": "Lowercase"},
        "pre_tokenizer": {"type": "Whitespace"}, "truncation": None, "padding": None, "post_processor": None,
        "decoder": None, "model": {"type": "WordLevel", "vocab": vocabulary, "unk_token": "[UNK]"}}))
    return (f'[quipu.embedding]\nauto_embed = true\nmodel_path = "{model}"\ntokenizer_path = "{tokenizer}"\n'
            f"dimension = {size}\n[quipu.search]\nkeyword = true\n")
