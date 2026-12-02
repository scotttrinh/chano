import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import httpx
import pytest
from delivery import BROWSER, BuiltSite, invoke
from site_contract import SITE, one, parse, text

PAGES = json.loads(Path(__file__).with_name("inventory.json").read_bytes())["pages"]
SIMPLE = (None, "*/*", "text/html")


@pytest.fixture(scope="module")
def static_http(built_site):
    handler = partial(SimpleHTTPRequestHandler, directory=built_site.output / "static")
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
            ) as client:
                del client.headers["accept"]
                yield client
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("accept", [*SIMPLE, BROWSER])
@pytest.mark.parametrize("path", PAGES)
def test_dev_navigation(dev_request, path, accept):
    for method in ("GET", "HEAD"):
        response = dev_request(method, path, accept)
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == "text/html"
        if method == "HEAD":
            assert response.content == b""
        else:
            assert text(one(parse(response.content), ".//h1")) == PAGES[path]["h1"]


@pytest.mark.parametrize("path", ["/guides/", "/reference/"])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_section_index_redirect(dev_request, method, path):
    query = "?from=email%2Fdocs&tag=one&tag=two"
    response = dev_request(method, path + query, BROWSER)
    (redirect,) = response.history
    assert redirect.status_code == 308
    assert redirect.headers["location"] == path[:-1] + query
    assert response.status_code == 200
    assert response.request.method == method


@pytest.mark.slow
@pytest.mark.parametrize("path", PAGES)
def test_built_navigation(built_site: BuiltSite, static_http, path):
    # The config picks the delivery source; serve static bytes over HTTP and
    # invoke the packaged function using the same event as the Vercel runtime.
    static = built_site.output / "static"
    artifact = built_site.destination(path, "GET", None)
    assert artifact and artifact.is_relative_to(static) and artifact.suffix == ".html"
    html = artifact.read_bytes()
    assert html
    for method in ("GET", "HEAD"):
        expected = html if method == "GET" else b""
        for accept in SIMPLE:
            assert built_site.destination(path, method, accept) == artifact
            headers = {"Accept": accept} if accept is not None else {}
            response = static_http.request(
                method, "/" + artifact.relative_to(static).as_posix(), headers=headers
            )
            assert response.status_code == 200
            assert response.headers["content-type"].split(";")[0] == "text/html"
            assert response.content == expected

        functions = built_site.output / "functions"
        (snapshot,) = functions.rglob("*.func")
        assert built_site.destination(path, method, BROWSER) == snapshot
        result = invoke(snapshot, method, built_site.canonical(path), BROWSER)
        assert result["statusCode"] == 200
        headers = {k.lower(): v for k, v in result["headers"].items()}
        assert headers["content-type"][0].split(";")[0] == "text/html"
        assert result["body"].encode() == expected


@pytest.mark.slow
def test_built_assets(built_site, static_http):
    assert built_site.destination("/site.css", "GET", "text/css") == (
        built_site.output / "static/site.css"
    )
    css = static_http.get("/site.css")
    assert css.status_code == 200
    assert css.headers["content-type"].split(";")[0] == "text/css"
    assert css.content == (SITE / "public/site.css").read_bytes()
    assert built_site.destination("/unknown-page", "GET", BROWSER) is None
    assert static_http.get("/unknown-page").status_code == 404
    assert not list(built_site.output.rglob("*.prerender-config.json"))
