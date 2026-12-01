from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any

import pytest

from chano import Boundary, create_app
from chano.queues import discover_queues
from chano.routing import discover_routes
from chano.schedules import discover_schedules
from tests.helpers import make_client, write_project


# @lat: [[tests#Directory conventions#Valid directory markers]]
@pytest.mark.parametrize(
    ("rel_file", "url_path", "function", "rank", "pattern"),
    [
        ("app/_console/users/route.py", "/users", "users", (0,), None),
        (
            "app/incident_id_/route.py",
            "/{incident_id}",
            "[incident_id]",
            (1,),
            r"^/([^/]+)$",
        ),
        (
            "app/path__/route.py",
            "/{path:path}",
            "[...path]",
            (2,),
            r"^/(.+)$",
        ),
        ("app/sla_check/route.py", "/sla_check", "sla_check", (0,), None),
        ("app/a__b/route.py", "/a__b", "a__b", (0,), None),
    ],
)
def test_valid_directory_name_classification(
    tmp_path: Path,
    isolated_project_imports: None,
    rel_file: str,
    url_path: str,
    function: str,
    rank: tuple[int, ...],
    pattern: str | None,
):
    write_project(tmp_path, {rel_file: 'def GET():\n    return {"ok": True}\n'})
    [route] = discover_routes(tmp_path / "app")
    assert route.url_path == url_path
    assert route.function == function
    assert route.rank == rank
    assert route.pattern == pattern


# @lat: [[tests#Directory conventions#Rejected directory names]]
@pytest.mark.parametrize(
    ("bad_dir", "match"),
    [
        ("_", "not allowed"),
        ("__foo", "not allowed"),
        ("_x_", "leading and trailing"),
        ("_x__", "leading and trailing"),
        ("x___", "three or more"),
        ("_1", "valid Python identifier"),
        ("_class", "keyword"),
        ("class", "segment="),
        ("class_", "segment="),
        ("import__", "segment="),
        ("(group)", "Boundary(segment=...)"),
        ("[param]", "Boundary(segment=...)"),
        ("[...path]", "Boundary(segment=...)"),
        ("status.json", "Boundary(segment=...)"),
        ("sign-in", "Boundary(segment=...)"),
    ],
)
def test_rejected_directory_names(
    tmp_path: Path,
    isolated_project_imports: None,
    bad_dir: str,
    match: str,
):
    write_project(
        tmp_path,
        {f"app/{bad_dir}/route.py": 'def GET():\n    return {"ok": True}\n'},
    )
    with pytest.raises(ValueError) as exc_info:
        discover_routes(tmp_path / "app")
    assert match in str(exc_info.value)


# @lat: [[tests#Directory conventions#App dir name and ignored directories]]
def test_app_dir_name_validation_and_ignored_dirs(
    tmp_path: Path, isolated_project_imports: None
):
    for bad_app_name in ("my-app", "class"):
        bad_dir = tmp_path / bad_app_name
        write_project(
            bad_dir,
            {"route.py": 'def GET():\n    return {"ok": True}\n'},
        )
        with pytest.raises(ValueError, match="app directory name"):
            discover_routes(bad_dir)

    good = tmp_path / "good_proj"
    write_project(
        good,
        {
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "app/.hidden/route.py": 'def GET():\n    return {"hidden": True}\n',
            "app/__pycache__/route.py": 'def GET():\n    return {"cache": True}\n',
        },
    )
    routes = discover_routes(good / "app")
    assert [r.url_path for r in routes] == ["/"]


# @lat: [[tests#Directory conventions#Boundary segment grammar]]
@pytest.mark.parametrize(
    "segment",
    [
        "sign-in",
        "status.json",
        "_health",
        "v1.0~beta",
        "{incident_id}",
        "{path:path}",
    ],
)
def test_boundary_segment_valid_grammar(segment: str):
    boundary = Boundary(segment=segment)
    assert boundary.segment == segment


# @lat: [[tests#Directory conventions#Boundary segment invalid grammar]]
@pytest.mark.parametrize(
    "segment",
    [
        "",
        ".",
        "..",
        "a/b",
        "has space",
        "prefix-{id}",
        "{id}.json",
        "{a}-{b}",
        "{id:int}",
        "{}",
        "{123}",
        "{class}",
        "{import:path}",
    ],
)
def test_boundary_segment_rejects_invalid_grammar(segment: str):
    with pytest.raises(ValueError, match="segment"):
        Boundary(segment=segment)


def test_boundary_segment_rejects_non_string():
    bad_segment: Any = 123
    with pytest.raises(TypeError, match="segment"):
        Boundary(segment=bad_segment)


def _boundary_segment_source(segment: str) -> str:
    return f"from chano import Boundary\nboundary = Boundary(segment={segment!r})\n"


# @lat: [[tests#Directory conventions#Boundary segment agreement]]
@pytest.mark.parametrize(
    ("dir_name", "segment", "url_path", "function", "rank"),
    [
        ("sign_in", "sign-in", "/sign-in", "sign-in", (0,)),
        ("status_json", "status.json", "/status.json", "status.json", (0,)),
        ("health", "_health", "/_health", "_health", (0,)),
        ("detail", "{incident_id}", "/{incident_id}", "[incident_id]", (1,)),
        ("files", "{path:path}", "/{path:path}", "[...path]", (2,)),
        ("incident_id_", "{incident_id}", "/{incident_id}", "[incident_id]", (1,)),
        ("path__", "{path:path}", "/{path:path}", "[...path]", (2,)),
    ],
)
def test_boundary_segment_agreement_allowed(
    tmp_path: Path,
    isolated_project_imports: None,
    dir_name: str,
    segment: str,
    url_path: str,
    function: str,
    rank: tuple[int, ...],
):
    write_project(
        tmp_path,
        {
            f"app/{dir_name}/boundary.py": _boundary_segment_source(segment),
            f"app/{dir_name}/route.py": 'def GET():\n    return {"ok": True}\n',
        },
    )
    [route] = discover_routes(tmp_path / "app")
    assert route.url_path == url_path
    assert route.function == function
    assert route.rank == rank


# @lat: [[tests#Directory conventions#Boundary segment conflicts]]
@pytest.mark.parametrize(
    ("boundary_rel", "route_rel", "segment", "expected_parts"),
    [
        (
            "app/incident_id_/boundary.py",
            "app/incident_id_/route.py",
            "{id}",
            ("incident_id_", "{incident_id}", "{id}"),
        ),
        (
            "app/incident_id_/boundary.py",
            "app/incident_id_/route.py",
            "literal",
            ("incident_id_", "{incident_id}", "literal"),
        ),
        (
            "app/path__/boundary.py",
            "app/path__/route.py",
            "{rest:path}",
            ("path__", "{path:path}", "{rest:path}"),
        ),
        (
            "app/path__/boundary.py",
            "app/path__/route.py",
            "{path}",
            ("path__", "{path:path}", "{path}"),
        ),
        (
            "app/_console/boundary.py",
            "app/_console/users/route.py",
            "console",
            ("_console", "console"),
        ),
        (
            "app/boundary.py",
            "app/route.py",
            "api",
            ("base_path", "api"),
        ),
    ],
)
def test_boundary_segment_conflicts_rejected(
    tmp_path: Path,
    isolated_project_imports: None,
    boundary_rel: str,
    route_rel: str,
    segment: str,
    expected_parts: tuple[str, ...],
):
    write_project(
        tmp_path,
        {
            boundary_rel: _boundary_segment_source(segment),
            route_rel: 'def GET():\n    return {"ok": True}\n',
        },
    )
    with pytest.raises(ValueError) as exc_info:
        discover_routes(tmp_path / "app")
    message = str(exc_info.value)
    for part in expected_parts:
        assert part in message


# @lat: [[tests#Directory conventions#Boundary segment child inheritance and unused]]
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
    [route] = discover_routes(tmp_path / "app")
    assert route.url_path == "/incidents/{incident_id}/updates"
    assert route.function == "incidents/[incident_id]/updates"

    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/incidents/42/updates").json() == {"id": "42"}


# @lat: [[tests#Directory conventions#Duplicate URLs rejected]]
@pytest.mark.parametrize(
    ("files", "file_a", "file_b"),
    [
        (
            {
                "app/_a/users/route.py": "def GET():\n    return {}\n",
                "app/_b/users/route.py": "def GET():\n    return {}\n",
            },
            "_a/users/route.py",
            "_b/users/route.py",
        ),
        (
            {
                "app/items/id_/route.py": "def GET(id: str):\n    return {}\n",
                "app/items/item_id_/route.py": (
                    "def GET(item_id: str):\n    return {}\n"
                ),
            },
            "items/id_/route.py",
            "items/item_id_/route.py",
        ),
        (
            {
                "app/files/a__/route.py": "def GET(a: str):\n    return {}\n",
                "app/files/b__/route.py": "def GET(b: str):\n    return {}\n",
            },
            "files/a__/route.py",
            "files/b__/route.py",
        ),
        (
            {
                "app/sign_in/boundary.py": _boundary_segment_source("sign-in"),
                "app/sign_in/route.py": "def GET():\n    return {}\n",
                "app/login/boundary.py": _boundary_segment_source("sign-in"),
                "app/login/route.py": "def GET():\n    return {}\n",
            },
            "login/route.py",
            "sign_in/route.py",
        ),
    ],
)
def test_duplicate_urls_rejected(
    tmp_path: Path,
    isolated_project_imports: None,
    files: dict[str, str],
    file_a: str,
    file_b: str,
):
    write_project(tmp_path, files)
    with pytest.raises(ValueError, match="duplicate") as exc_info:
        discover_routes(tmp_path / "app")
    message = str(exc_info.value)
    assert file_a in message
    assert file_b in message


# @lat: [[tests#Directory conventions#Module directory collisions rejected]]
def test_module_directory_collisions_rejected(
    tmp_path: Path, isolated_project_imports: None
):
    route_proj = tmp_path / "route_proj"
    write_project(
        route_proj,
        {
            "app/items.py": "X = 1\n",
            "app/items/route.py": "def GET():\n    return {}\n",
        },
    )
    with pytest.raises(ValueError, match="collision"):
        discover_routes(route_proj / "app")

    stem_proj = tmp_path / "stem_proj"
    write_project(
        stem_proj,
        {
            "app/route.py": "def GET():\n    return {}\n",
            "app/route/__init__.py": "",
        },
    )
    with pytest.raises(ValueError, match="collision"):
        discover_routes(stem_proj / "app")

    queue_proj = tmp_path / "queue_proj"
    write_project(
        queue_proj,
        {
            "app/jobs.py": "X = 1\n",
            "app/jobs/queue.py": (
                'topic = "jobs"\ndef CONSUME(payload: dict):\n    return payload\n'
            ),
        },
    )
    with pytest.raises(ValueError, match="collision"):
        discover_queues(queue_proj / "app")

    sched_proj = tmp_path / "sched_proj"
    write_project(
        sched_proj,
        {
            "app/nightly.py": "X = 1\n",
            "app/nightly/schedule.py": (
                'schedule = "0 0 * * *"\ndef RUN():\n    return {}\n'
            ),
        },
    )
    with pytest.raises(ValueError, match="collision"):
        discover_schedules(sched_proj / "app")


# @lat: [[tests#Directory conventions#Queues and schedules conventions]]
def test_queues_and_schedules_directory_conventions(
    tmp_path: Path, isolated_project_imports: None
):
    # Groups omitted, literal Boundary(segment=...) ignored for queue/schedule names.
    ok_proj = tmp_path / "ok"
    write_project(
        ok_proj,
        {
            "app/_internal/sign_in/boundary.py": _boundary_segment_source("sign-in"),
            "app/_internal/sign_in/queue.py": (
                'topic = "auth"\ndef CONSUME(payload: dict):\n    return payload\n'
            ),
            "app/_internal/sign_in/schedule.py": (
                'schedule = "0 * * * *"\ndef RUN():\n    return {}\n'
            ),
        },
    )
    assert [q.function for q in discover_queues(ok_proj / "app")] == ["_queues/sign_in"]
    assert [s.function for s in discover_schedules(ok_proj / "app")] == [
        "_schedules/sign_in"
    ]

    # Dynamic by name marker rejected for queues & schedules.
    for marker_dir in ("id_", "path__"):
        dyn_proj = tmp_path / f"dyn_{marker_dir}"
        write_project(
            dyn_proj,
            {
                f"app/{marker_dir}/queue.py": (
                    'topic = "t"\ndef CONSUME(payload: dict):\n    return payload\n'
                ),
                f"app/{marker_dir}/schedule.py": (
                    'schedule = "0 * * * *"\ndef RUN():\n    return {}\n'
                ),
            },
        )
        with pytest.raises(ValueError, match="dynamic|catch-all"):
            discover_queues(dyn_proj / "app")
        with pytest.raises(ValueError, match="dynamic|catch-all"):
            discover_schedules(dyn_proj / "app")

    # Dynamic/catch-all by Boundary(segment=...) rejected for queues & schedules.
    for idx, seg in enumerate(("{id}", "{path:path}")):
        seg_proj = tmp_path / f"seg_{idx}"
        write_project(
            seg_proj,
            {
                "app/detail/boundary.py": _boundary_segment_source(seg),
                "app/detail/queue.py": (
                    'topic = "t"\ndef CONSUME(payload: dict):\n    return payload\n'
                ),
                "app/detail/schedule.py": (
                    'schedule = "0 * * * *"\ndef RUN():\n    return {}\n'
                ),
            },
        )
        with pytest.raises(ValueError, match="dynamic|catch-all"):
            discover_queues(seg_proj / "app")
        with pytest.raises(ValueError, match="dynamic|catch-all"):
            discover_schedules(seg_proj / "app")


# @lat: [[tests#Directory conventions#Literal folder matching parameter warns]]
def test_literal_directory_matching_handler_param_warns(
    tmp_path: Path, isolated_project_imports: None
):
    warn_proj = tmp_path / "warn"
    write_project(
        warn_proj,
        {
            "app/incidents/incident_id/route.py": (
                'def GET(incident_id: str):\n    return {"id": incident_id}\n'
            ),
        },
    )
    with pytest.warns(UserWarning, match="incident_id_"):
        routes = discover_routes(warn_proj / "app")
    assert [r.url_path for r in routes] == ["/incidents/incident_id"]

    # Dynamic marker and explicit segment emit no warning.
    clean_proj = tmp_path / "clean"
    write_project(
        clean_proj,
        {
            "app/incidents/incident_id_/route.py": (
                'def GET(incident_id: str):\n    return {"id": incident_id}\n'
            ),
            "app/services/detail/boundary.py": _boundary_segment_source("{service_id}"),
            "app/services/detail/route.py": (
                'def GET(service_id: str):\n    return {"id": service_id}\n'
            ),
        },
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        discover_routes(clean_proj / "app")
    assert caught == []


# @lat: [[tests#Directory conventions#Non-ASCII dynamic parameter identifiers]]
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
                "from .views import fmt\n\n"
                'def GET(\u212a: str):\n    return {"kelvin": fmt(\u212a)}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    client = make_client(app)
    assert client("GET", "/mid/hello").json() == {"mid": "hello"}
    assert client("GET", "/kelvin/300").json() == {"kelvin": "k:300"}

    # Python `import` NFKC-normalizes identifiers: `app.K_.views` -> `app.K_.views`.
    ns: dict[str, Any] = {}
    exec(
        "import app.kelvin.\u212a_.views as views\n"
        "from app.kelvin.\u212a_ import route\n",
        ns,
    )
    ns["views"].PREFIX = "patched:"
    assert client("GET", "/kelvin/300").json() == {"kelvin": "patched:300"}
    assert ns["route"].GET("400") == {"kelvin": "patched:400"}

    # OpenAPI path template and parameter name both use NFKC-normalized `K`.
    schema = app.openapi()
    assert "/kelvin/{K}" in schema["paths"]
    kelvin_params = schema["paths"]["/kelvin/{K}"]["get"]["parameters"]
    assert [(p["name"], p["in"], p["required"]) for p in kelvin_params] == [
        ("K", "path", True)
    ]


# @lat: [[tests#Directory conventions#Orphan boundary directories validated]]
def test_orphan_boundary_directory_paths_validated(
    tmp_path: Path, isolated_project_imports: None
):
    bad_proj = tmp_path / "bad_boundary"
    write_project(
        bad_proj,
        {
            "app/sign-in/boundary.py": (
                "from chano import Boundary\nboundary = Boundary()\n"
            ),
        },
    )
    with pytest.raises(ValueError, match="sign-in"):
        discover_routes(bad_proj / "app")
    with pytest.raises(ValueError, match="sign-in"):
        discover_queues(bad_proj / "app")
    with pytest.raises(ValueError, match="sign-in"):
        discover_schedules(bad_proj / "app")

    conflict_proj = tmp_path / "conflict_boundary"
    write_project(
        conflict_proj,
        {
            "app/_console/boundary.py": (
                'from chano import Boundary\nboundary = Boundary(segment="bad")\n'
            ),
        },
    )
    with pytest.raises(ValueError, match="_console"):
        discover_routes(conflict_proj / "app")


# @lat: [[tests#Directory conventions#Literal folder warning follows method aliases]]
def test_literal_directory_warning_follows_method_aliases(
    tmp_path: Path, isolated_project_imports: None
):
    assign_proj = tmp_path / "assign"
    write_project(
        assign_proj,
        {
            "app/incidents/incident_id/route.py": (
                'def fetch(incident_id: str):\n    return {"id": incident_id}\n\n'
                "GET = fetch\n"
            ),
        },
    )
    with pytest.warns(UserWarning, match="incident_id_"):
        discover_routes(assign_proj / "app")

    ann_proj = tmp_path / "ann"
    write_project(
        ann_proj,
        {
            "app/incidents/incident_id/route.py": (
                "from typing import Any\n\n"
                'def fetch(incident_id: str):\n    return {"id": incident_id}\n\n'
                "GET: Any = fetch\n"
            ),
        },
    )
    with pytest.warns(UserWarning, match="incident_id_"):
        discover_routes(ann_proj / "app")


# @lat: [[tests#Directory conventions#NFKC-colliding sibling names rejected]]
def test_nfkc_colliding_sibling_names_rejected(
    tmp_path: Path, isolated_project_imports: None
):
    from chano._primitives import load_module

    # NFKC-equivalent sibling directories (ASCII K vs fullwidth Ｋ) collide on
    # Python module name `app.K.route` and must fail at discovery rather than
    # silently serving the first handler for both URLs.
    dir_proj = tmp_path / "nfkc_dirs"
    write_project(
        dir_proj,
        {
            "app/K/route.py": 'def GET():\n    return {"dir": "ascii"}\n',
            "app/\uff2b/route.py": 'def GET():\n    return {"dir": "fullwidth"}\n',
        },
    )
    with pytest.raises(ValueError, match="NFKC"):
        discover_routes(dir_proj / "app")
    with pytest.raises(ValueError, match="NFKC"):
        create_app(dir_proj / "app")

    # Direct load_module calls (bypassing discovery) must also refuse to reuse
    # a subpackage or module loaded from a different NFKC-colliding directory.
    first = load_module(dir_proj / "app" / "K" / "route.py", app_dir=dir_proj / "app")
    assert first.GET() == {"dir": "ascii"}
    with pytest.raises(ValueError, match="collision"):
        load_module(
            dir_proj / "app" / "\uff2b" / "route.py",
            app_dir=dir_proj / "app",
        )

    # Reverse order: loading fullwidth first, then ASCII second.
    rev_proj = tmp_path / "nfkc_dirs_rev"
    write_project(
        rev_proj,
        {
            "app/K/route.py": 'def GET():\n    return {"dir": "ascii"}\n',
            "app/\uff2b/route.py": 'def GET():\n    return {"dir": "fullwidth"}\n',
        },
    )
    first_rev = load_module(
        rev_proj / "app" / "\uff2b" / "route.py",
        app_dir=rev_proj / "app",
    )
    assert first_rev.GET() == {"dir": "fullwidth"}
    with pytest.raises(ValueError, match="collision"):
        load_module(rev_proj / "app" / "K" / "route.py", app_dir=rev_proj / "app")

    # Direct load_module calls on NFKC-colliding sibling files in the same dir.
    file_proj = tmp_path / "nfkc_files"
    write_project(
        file_proj,
        {
            "app/K.py": 'VAL = "ascii"\n',
            "app/\uff2b.py": 'VAL = "fullwidth"\n',
        },
    )
    loaded_k = load_module(file_proj / "app" / "K.py", app_dir=file_proj / "app")
    assert loaded_k.VAL == "ascii"
    with pytest.raises(ValueError, match="collision"):
        load_module(file_proj / "app" / "\uff2b.py", app_dir=file_proj / "app")

    # NFKC-equivalent module/directory collisions: K.py beside Ｋ/, and Ｋ.py beside K/.
    mod_dir_proj = tmp_path / "nfkc_mod_dir"
    write_project(
        mod_dir_proj,
        {
            "app/K.py": "X = 1\n",
            "app/\uff2b/route.py": 'def GET():\n    return {"dir": "fullwidth"}\n',
        },
    )
    with pytest.raises(ValueError, match="module/directory collision"):
        discover_routes(mod_dir_proj / "app")

    dir_mod_proj = tmp_path / "nfkc_dir_mod"
    write_project(
        dir_mod_proj,
        {
            "app/\uff2b.py": "X = 1\n",
            "app/K/route.py": 'def GET():\n    return {"dir": "ascii"}\n',
        },
    )
    with pytest.raises(ValueError, match="module/directory collision"):
        discover_routes(dir_mod_proj / "app")

    # NFKC-equivalent sibling directories also fail queue/schedule discovery.
    prim_proj = tmp_path / "nfkc_primitives"
    write_project(
        prim_proj,
        {
            "app/K/queue.py": (
                'topic = "a"\ndef CONSUME(payload: dict):\n    return payload\n'
            ),
            "app/\uff2b/queue.py": (
                'topic = "b"\ndef CONSUME(payload: dict):\n    return payload\n'
            ),
        },
    )
    with pytest.raises(ValueError, match="NFKC"):
        discover_queues(prim_proj / "app")


# @lat: [[tests#Directory conventions#Routes load before queues and schedules]]
def test_create_app_loads_routes_before_queues_and_schedules(
    tmp_path: Path, isolated_project_imports: None
):
    write_project(
        tmp_path,
        {
            "app/\uff2b/route.py": ('def GET():\n    return {"from": "fullwidth"}\n'),
            "app/queue.py": (
                "from app.\uff2b.route import GET\n\n"
                'topic = "events"\n'
                "def CONSUME(payload: dict):\n"
                '    return {"route": GET(), "payload": payload}\n'
            ),
            "app/schedule.py": (
                "from app.\uff2b.route import GET\n\n"
                'schedule = "0 * * * *"\n'
                "def RUN():\n"
                '    return {"route": GET()}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/\uff2b").json() == {"from": "fullwidth"}
    assert len(app.queues) == 1
    assert len(app.schedules) == 1
