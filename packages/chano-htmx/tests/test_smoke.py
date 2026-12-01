import importlib.util


def test_chano_htmx_imports_chano():
    import chano
    import chano_htmx

    assert chano_htmx.__version__ == "0.1.0"
    assert hasattr(chano, "Boundary")
    assert importlib.util.find_spec("chano_htmx.renderer") is None
    assert importlib.util.find_spec("chano_htmx.negotiate") is None
