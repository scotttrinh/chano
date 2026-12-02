import shutil
import subprocess
import sys

import pytest
from site_contract import SITE, static_source


@pytest.fixture(scope="session")
def fetch_site(tmp_path_factory):
    # Build from current sources every run; never replace a developer's dist/.
    root = tmp_path_factory.mktemp("docs-site")
    shutil.copy2(SITE / "build.py", root)
    for directory in ("content", "static"):
        (root / directory).symlink_to(SITE / directory, target_is_directory=True)
    subprocess.run([sys.executable, root / "build.py"], check=True)
    return static_source(root / "dist")
