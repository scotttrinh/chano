import asyncio
import subprocess
import sys
from collections.abc import Callable
from functools import cache
from pathlib import Path

import httpx
import pytest
from delivery import BuiltSite
from site_contract import SITE, Fetch


@pytest.fixture(scope="session")
def dev_request() -> Callable[[str, str, str | None], httpx.Response]:
    with pytest.MonkeyPatch.context() as path:
        path.syspath_prepend(SITE)
        from site_dev import create_app

        app = create_app(SITE)

    def request(method: str, path: str, accept: str | None) -> httpx.Response:
        async def send() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://docs.test",
                follow_redirects=True,
            ) as client:
                del client.headers["accept"]
                headers = {"accept": accept} if accept is not None else {}
                return await client.request(method, path, headers=headers)

        return asyncio.run(send())

    return request


@pytest.fixture(scope="session")
def built_site(tmp_path_factory: pytest.TempPathFactory) -> BuiltSite:
    # Native build to invoke the packaged handler on the test host. Production
    # keeps Chano's Linux target; neither build consumes the other's output.
    output = tmp_path_factory.mktemp("site-build") / "output"
    subprocess.run(
        [
            Path(sys.executable).with_name("chano"),
            "build",
            "--platform",
            "native",
            "--python",
            f"{sys.version_info.major}.{sys.version_info.minor}",
            "--output",
            output,
        ],
        cwd=SITE,
        check=True,
    )
    return BuiltSite(output)


@pytest.fixture(
    scope="session", params=["dev", pytest.param("built", marks=pytest.mark.slow)]
)
def fetch_site(request: pytest.FixtureRequest) -> Fetch:
    if request.param == "built":
        return request.getfixturevalue("built_site").fetch

    dev = request.getfixturevalue("dev_request")

    @cache
    def fetch(path: str) -> bytes | None:
        response = dev("GET", path, "text/html")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.content

    return fetch
