"""One-off cutover check: compare OLD_DIST NEW_VERCEL_OUTPUT, not serialized HTML."""

import argparse
import json
from pathlib import Path

from delivery import BuiltSite
from site_contract import document, observations, one, static_source


def compare(old_dist: Path, output: Path) -> None:
    old = static_source(old_dist)
    new = BuiltSite(output).fetch
    paths = json.loads(Path(__file__).with_name("inventory.json").read_bytes())["pages"]
    for path in paths:
        before, after = document(old, path), document(new, path)
        old_values = observations(before, one(before, ".//body"))
        new_values = observations(after, one(after, ".//body"))
        for field, value in old_values.items():
            assert new_values[field] == value, f"{path}: changed {field}"
    css = new("/site.css")
    assert css and css == old("/site.css"), "changed /site.css"
    print(f"{len(paths)} documents and /site.css match")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_dist", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    compare(args.old_dist, args.output)
