"""Resolve the site's small subset of Build Output API rules in emitted order."""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from site_contract import SITE

BROWSER = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


def invoke(function: Path, method: str, path: str, accept: str) -> dict:
    # Start in the function directory without the workspace site-packages: the
    # configured handler must be runnable with only its packaged dependencies.
    script = """\
import importlib, json, sys
from pathlib import Path
config = json.loads(Path('.vc-config.json').read_bytes())
module, attr = config['handler'].rsplit('.', 1)
handler = getattr(importlib.import_module(module), attr)
print(json.dumps(handler({'body': sys.stdin.read()}, None)))
"""
    result = subprocess.run(
        [sys.executable, "-ES", "-c", script],
        input=json.dumps(
            {"method": method, "path": path, "headers": {"accept": accept}}
        ),
        cwd=function,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


class BuiltSite:
    def __init__(self, output: Path) -> None:
        self.output = output
        config = json.loads((output / "config.json").read_bytes())
        assert config["version"] == 3
        self.rules = config["routes"]
        self.project = tomllib.loads((SITE.parents[1] / "vercel.toml").read_text())

    def canonical(self, path: str) -> str:
        if (
            self.project.get("trailingSlash") is False
            and path != "/"
            and path.endswith("/")
        ):
            return path[:-1]
        return path

    def destination(self, path: str, method: str, accept: str | None) -> Path | None:
        path = self.canonical(path)
        for rule in self.rules:
            if rule == {"handle": "filesystem"}:
                if (asset := self.output / "static" / path.lstrip("/")).is_file():
                    return asset
                continue
            if not re.fullmatch(rule["src"], path) or method not in rule.get(
                "methods", [method]
            ):
                continue
            for condition in (*rule.get("has", []), *rule.get("missing", [])):
                assert (condition["type"], condition["key"].lower()) == (
                    "header",
                    "accept",
                )
            if rule.get("missing") and accept is not None:
                continue
            if any(accept not in c["value"]["inc"] for c in rule.get("has", [])):
                continue
            dest = rule["dest"].lstrip("/")
            if (artifact := self.output / "static" / dest).is_file():
                return artifact
            function = self.output / "functions" / f"{dest}.func"
            assert function.is_dir(), f"{path} rewrites to missing /{dest}"
            return function
        return None

    def fetch(self, path: str) -> bytes | None:
        dest = self.destination(path, "GET", "text/html")
        return dest.read_bytes() if dest is not None else None
