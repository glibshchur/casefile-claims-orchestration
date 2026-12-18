import casefile


def test_package_installs_and_imports():
    # Guards the src/ layout: if packaging breaks, this fails before anything else does.
    assert casefile.__version__ == "0.1.0"
