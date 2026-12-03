from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chano import Boundary, create_app
from tests.helpers import make_client, write_project


def _boundary_segment_source(segment: str) -> str:
    return f"from chano import Boundary\nboundary = Boundary(segment={segment!r})\n"


def test_folder_routes_choose_the_most_specific_match(
    tmp_path, isolated_project_imports
):
    write_project(
        tmp_path,
        {
            "app/_console/items/new/route.py": "def GET(): return 'new'",
            "app/_console/items/id_/route.py": "def GET(id: str): return {'id': id}",
            "app/_console/items/path__/route.py": """\
def GET(path: str): return {'path': path}
POST = GET
""",
            "app/_console/items/path__/boundary.py": _boundary_segment_source(
                "{path:path}"
            ),
            "app/status_json/boundary.py": _boundary_segment_source("status.json"),
            "app/status_json/route.py": "def GET(): return 'online'",
        },
    )
    client = make_client(create_app(tmp_path / "app"))
    assert client("GET", "/status.json").json() == "online"
    assert client("GET", "/status_json").status_code == 404
    assert client("GET", "/_console/items/new").status_code == 404
    assert client("GET", "/items/new").json() == "new"

    segment = st.text(alphabet="abc012-_", min_size=1, max_size=10)

    @settings(max_examples=32)
    @given(first=segment, rest=st.lists(segment, min_size=1, max_size=4))
    def captures(first, rest):
        assert client("GET", f"/items/{first}").json() == {"id": first}
        refused = client("POST", f"/items/{first}")
        assert refused.status_code == 405
        assert refused.headers["allow"] == "GET, HEAD, OPTIONS"
        path = "/".join([first, *rest])
        assert client("GET", f"/items/{path}").json() == {"path": path}

    captures()


@pytest.mark.parametrize(
    "bad_dir,match",
    [
        ("__foo", "not allowed"),
        ("_x_", "leading and trailing"),
        ("x___", "three or more"),
        ("_1", "valid Python identifier"),
        ("class", "segment="),
        ("sign-in", "Boundary\\(segment"),
    ],
)
def test_invalid_route_directory_reports_its_spelling(
    tmp_path, isolated_project_imports, bad_dir, match
):
    write_project(tmp_path, {f"app/{bad_dir}/route.py": "def GET(): return 1"})
    with pytest.raises(ValueError, match=match) as error:
        create_app(tmp_path / "app")
    assert bad_dir in str(error.value)


def test_ignores_hidden_directories(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/route.py": "def GET(): return 'root'",
            "app/.hidden/route.py": "raise RuntimeError()",
            "app/__pycache__/route.py": "raise RuntimeError()",
        },
    )
    client = make_client(create_app(tmp_path / "app"))
    assert client("GET", "/").json() == "root"
    assert client("GET", "/.hidden").status_code == 404


@pytest.mark.parametrize(
    "segment", ["", "..", "a/b", "{id}.json", "{id:int}", "{class}"]
)
def test_boundary_rejects_invalid_segment(segment):
    with pytest.raises(ValueError, match="segment"):
        Boundary(segment=segment)


@pytest.mark.parametrize(
    "directory,segment,diagnostic",
    [
        ("app/id_", "{other}", "id_"),
        ("app/path__", "{path}", "path__"),
        ("app/_group", "visible", "_group"),
        ("app", "v1", "base_path"),
    ],
)
def test_conflicting_boundary_segment(
    tmp_path, isolated_project_imports, directory, segment, diagnostic
):
    write_project(
        tmp_path, {f"{directory}/boundary.py": _boundary_segment_source(segment)}
    )
    with pytest.raises(ValueError, match=diagnostic):
        create_app(tmp_path / "app")


@pytest.mark.parametrize(
    "a,b",
    [("_a/users", "_b/users"), ("items/id_", "items/key_"), ("files/a__", "files/b__")],
)
def test_duplicate_public_paths_name_both_routes(
    tmp_path, isolated_project_imports, a, b
):
    write_project(
        tmp_path, {f"app/{d}/route.py": "def GET(): return 1" for d in [a, b]}
    )
    with pytest.raises(ValueError, match="duplicate") as exc:
        create_app(tmp_path / "app")
    assert f"{a}/route.py" in str(exc.value)
    assert f"{b}/route.py" in str(exc.value)


@pytest.mark.parametrize(
    "files,reason",
    [
        (("K/route.py", "Ｋ/route.py"), "NFKC"),
        (("K.py", "Ｋ/route.py"), "collision"),
        (("route.py", "route/__init__.py"), "collision"),
    ],
)
def test_import_name_collisions_rejected(
    tmp_path, isolated_project_imports, files, reason
):
    write_project(tmp_path, {f"app/{f}": "def GET(): return 1" for f in files})
    with pytest.raises(ValueError, match=reason):
        create_app(tmp_path / "app")


@pytest.mark.parametrize("method", ["GET = fetch", "GET: object = fetch"])
def test_literal_directory_matching_handler_input_suggests_capture(
    tmp_path, isolated_project_imports, method
):
    write_project(
        tmp_path, {"app/id/route.py": f"def fetch(id: str): return id\n{method}"}
    )
    with pytest.warns(UserWarning, match="id_"):
        client = make_client(create_app(tmp_path / "app"))
    assert client("GET", "/id?id=literal").json() == "literal"


def test_boundary_segment_child_inheritance_and_unused(
    tmp_path: Path, isolated_project_imports: None
):
    write_project(
        tmp_path,
        {
            "app/incidents/detail/boundary.py": _boundary_segment_source(
                "{incident_id}"
            ),
            "app/incidents/detail/updates/route.py": (
                'def GET(incident_id: str):\n    return {"id": incident_id}\n'
            ),
            "app/unused/boundary.py": _boundary_segment_source("unused-slug"),
        },
    )
    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/incidents/42/updates").json() == {"id": "42"}


def test_non_ascii_dynamic_parameter_identifiers(
    tmp_path: Path, isolated_project_imports: None
):
    write_project(
        tmp_path,
        {
            "app/mid/a\u00b7b_/route.py": (
                'def GET(a\u00b7b: str):\n    return {"mid": a\u00b7b}\n'
            ),
            "app/kelvin/\u212a_/views.py": (
                'PREFIX = "k:"\n\ndef fmt(v: str) -> str:\n    return PREFIX + v\n'
            ),
            "app/kelvin/\u212a_/route.py": (
                "from app.kelvin.\u212a_.views import fmt\n\n"
                'def GET(\u212a: str):\n    return {"kelvin": fmt(\u212a)}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    client = make_client(app)
    assert client("GET", "/mid/hello").json() == {"mid": "hello"}
    assert client("GET", "/kelvin/300").json() == {"kelvin": "k:300"}

    # OpenAPI path template and parameter name both use NFKC-normalized `K`.
    schema = client("GET", "/openapi.json").json()
    assert "/kelvin/{K}" in schema["paths"]
    kelvin_params = schema["paths"]["/kelvin/{K}"]["get"]["parameters"]
    assert [(p["name"], p["in"], p["required"]) for p in kelvin_params] == [
        ("K", "path", True)
    ]


def test_queues_and_schedules_can_import_a_unicode_route(
    tmp_path: Path, isolated_project_imports: None
):
    write_project(
        tmp_path,
        {
            "app/\uff2b/route.py": ('def GET():\n    return {"from": "fullwidth"}\n'),
            "app/queue.py": (
                "from app.\uff2b.route import GET\n\n"
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="events")\n'
                "def CONSUME(payload: dict):\n"
                '    return {"route": GET(), "payload": payload}\n'
            ),
            "app/schedule.py": (
                "from app.\uff2b.route import GET\n\n"
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *")\n'
                "def RUN():\n"
                '    return {"route": GET()}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/\uff2b").json() == {"from": "fullwidth"}
    assert asyncio.run(app.dispatch_queue("events", {"id": 1})) == {
        "route": {"from": "fullwidth"},
        "payload": {"id": 1},
    }
    assert asyncio.run(app.run_schedule("index")) == {"route": {"from": "fullwidth"}}


@pytest.mark.parametrize("primitive", ["queue.py", "schedule.py"])
@pytest.mark.parametrize(
    "directory,override", [("id_", None), ("files", "{path:path}")]
)
def test_background_jobs_reject_dynamic_addresses(
    tmp_path, isolated_project_imports, primitive, directory, override
):
    files = {f"app/{directory}/{primitive}": ""}
    if override:
        files[f"app/{directory}/boundary.py"] = _boundary_segment_source(override)
    write_project(tmp_path, files)
    with pytest.raises(ValueError, match="dynamic|catch-all"):
        create_app(tmp_path / "app")
