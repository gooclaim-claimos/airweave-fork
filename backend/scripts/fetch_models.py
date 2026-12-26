"""Gooclaim: puts the small models Data Sources needs into its image (/Dockerfile), and tries each.

The names are the ones the code asks for: tests/unit/test_gooclaim_prepare.py holds them together.
"""

SPARSE = "Qdrant/bm25"
CHUNKER = "minishlab/potion-base-8M"
ENCODINGS = ("cl100k_base", "o200k_harmony")


def main() -> None:
    """Fetch each and use it: one that was fetched in part is found here, not by a tenant."""
    import tiktoken  # noqa: PLC0415
    from fastembed import SparseTextEmbedding  # noqa: PLC0415
    from model2vec import StaticModel  # noqa: PLC0415

    for name in ENCODINGS:
        assert tiktoken.get_encoding(name).encode("a policy")
    assert list(SparseTextEmbedding(SPARSE).embed(["a policy"]))
    assert len(StaticModel.from_pretrained(CHUNKER).encode(["a policy"]))
    print("every model is here")


if __name__ == "__main__":
    main()
