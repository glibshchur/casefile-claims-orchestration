from casefile.contracts.export import DEFAULT_DIR, SCHEMAS, render


def test_committed_schemas_match_the_models():
    # If this fails, a contract changed: run `make schemas` and commit the diff on purpose.
    for name, model in SCHEMAS.items():
        path = DEFAULT_DIR / f"{name}.schema.json"
        assert path.exists(), f"missing {path.name}; run `make schemas`"
        assert path.read_text() == render(model), f"{path.name} is stale; run `make schemas`"
