def test_chano_htmx_imports_chano():
    import chano
    import chano_htmx

    assert chano_htmx.__version__ == "0.1.0"
    assert hasattr(chano, "Boundary")
