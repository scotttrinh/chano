from __future__ import annotations

import subprocess
import sys
from base64 import b64decode
from dataclasses import dataclass
from typing import Annotated, Any

import msgspec
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import BaseModel

from chano import (
    Body,
    Boundary,
    Chano,
    Depends,
    MultipartBodyDecoder,
    Query,
    Upload,
)
from tests.helpers import make_client, simulate_missing_packages

BOUNDARY = b"upload-fixture"
HEADERS = {"content-type": f'multipart/form-data; boundary="{BOUNDARY.decode()}"'}
CRLF = b"\r\n"


def field(name: str, value: bytes, headers: bytes = b"") -> bytes:
    return (
        b"--"
        + BOUNDARY
        + CRLF
        + b'Content-Disposition: form-data; name="'
        + name.encode()
        + b'"'
        + headers
        + CRLF
        + CRLF
        + value
        + CRLF
    )


def multipart(*fields: bytes) -> bytes:
    return b"".join(fields) + b"--" + BOUNDARY + b"--" + CRLF


def make_upload_client(decoder: MultipartBodyDecoder | None = None):
    app = Chano(body_decoders=[decoder or MultipartBodyDecoder()])

    def upload(file: Upload | None = None) -> Upload | None:
        return file

    app.add_route("/upload", upload, ["POST"])
    return make_client(app)


def test_named_and_repeated_uploads_bind_alongside_coerced_form_fields():
    app = Chano(body_decoders=[MultipartBodyDecoder()])

    def POST(
        title: str,
        count: int,
        avatar: Annotated[Upload, Body(alias="portrait")],
        files: list[Upload],
        query: Annotated[str, Query()],
        agree: bool = False,
        limit: int | None = None,
        optional: Upload | None = None,
    ) -> dict[str, Any]:
        return {
            "title": title,
            "count": count,
            "avatar": avatar,
            "files": [upload.content.decode() for upload in files],
            "query": query,
            "agree": agree,
            "limit": limit,
            "optional": optional,
        }

    app.add_route("/upload", POST, ["POST"])
    client = make_client(app)
    response = client(
        "POST",
        "/upload?query=keep",
        headers=HEADERS,
        content=multipart(
            field("title", b"Old"),
            field("title", b"Tea"),
            field("count", b"2"),
            field(
                "portrait",
                b"hello",
                b'; filename="tea.txt"\r\nContent-Type: text/plain',
            ),
            field("files", b"a", b'; filename="a.txt"'),
            field("files", b"b", b'; filename="b.txt"'),
            field("agree", b"on"),
            field("limit", b""),
        ),
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "title": "Tea",
        "count": 2,
        "files": ["a", "b"],
        "query": "keep",
        "agree": True,
        "limit": None,
        "optional": None,
        "avatar": {
            "filename": "tea.txt",
            "content_type": "text/plain",
            "content": "aGVsbG8=",
        },
    }
    schema = client("GET", "/openapi.json").json()
    body = schema["paths"]["/upload"]["post"]["requestBody"]["content"]
    properties = body["multipart/form-data"]["schema"]["properties"]
    binary = {"type": "string", "format": "binary"}
    assert properties["portrait"] == binary
    assert properties["files"] == {"type": "array", "items": binary}
    assert properties["optional"]["anyOf"] == [binary, {"type": "null"}]
    assert body["application/json"]["schema"]["properties"]["portrait"] == {
        "$ref": "#/components/schemas/Upload"
    }


class Datagram(msgspec.Struct):
    count: int
    files: list[Upload]
    agree: bool = False


@dataclass
class DatagramData:
    count: int
    files: list[Upload]
    agree: bool = False


class DatagramPydantic(BaseModel):
    count: int
    files: list[Upload]
    agree: bool = False


@pytest.mark.parametrize("model", [Datagram, DatagramData, DatagramPydantic])
def test_upload_models_keep_distinct_json_and_multipart_schema(model):
    app = Chano(body_decoders=[MultipartBodyDecoder()])

    def POST(data: Any) -> dict[str, Any]:
        return {
            "count": data.count,
            "files": [u.filename for u in data.files],
            "agree": data.agree,
        }

    POST.__annotations__["data"] = model
    app.add_route("/upload", POST, ["POST"])
    client = make_client(app)
    response = client(
        "POST",
        "/upload",
        headers=HEADERS,
        content=multipart(
            field("count", b"2"), field("files", b"X", b'; filename="name"')
        ),
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"count": 2, "files": ["name"], "agree": False}
    spec = client("GET", "/openapi.json").json()
    schemas = spec["components"]["schemas"]
    content = spec["paths"]["/upload"]["post"]["requestBody"]["content"]

    def properties(media_type):
        schema = content[media_type]["schema"]
        if "$ref" in schema:
            schema = schemas[schema["$ref"].rsplit("/", 1)[1]]
        return schema["properties"]

    assert properties("multipart/form-data")["files"]["items"] == {
        "type": "string",
        "format": "binary",
    }
    assert "$ref" in properties("application/json")["files"]["items"]


def test_non_embedded_upload_and_optional_empty_form():
    app = Chano(body_decoders=[MultipartBodyDecoder()])

    def POST(file: Annotated[Upload, Body()]) -> Upload:
        return file

    app.add_route("/upload", POST, ["POST"])
    response = make_client(app)(
        "POST",
        "/upload",
        headers=HEADERS,
        content=multipart(field("unbound", b"", b'; filename=""')),
    )
    assert response.status_code == 200
    assert response.json() == {"filename": "", "content_type": None, "content": ""}
    response = make_upload_client()(
        "POST", "/upload", headers=HEADERS, content=multipart()
    )
    assert response.status_code == 200
    assert response.json() is None


@pytest.mark.parametrize(
    "annotation",
    [Upload, Upload | None, list[Upload], Datagram, DatagramData, DatagramPydantic],
)
def test_upload_requires_registration_for_endpoint_dependency_and_guard(annotation):
    def consumes(file):
        return None

    consumes.__annotations__["file"] = annotation

    def dependent(value: object = Depends(consumes)):
        return value

    def guarded():
        return None

    for handler, boundaries in [
        (consumes, ()),
        (dependent, ()),
        (guarded, (Boundary(guards=[consumes]),)),
    ]:
        with pytest.raises(TypeError, match="MultipartBodyDecoder"):
            Chano().add_route("/", handler, ["POST"], boundaries=boundaries)


def test_importing_chano_does_not_load_the_parser():
    subprocess.run(
        [
            sys.executable,
            "-c",
            'import chano, sys; assert "python_multipart" not in sys.modules',
        ],
        check=True,
    )


def test_body_schema_has_no_multipart_without_opt_in():
    app = Chano()

    def POST(body: Annotated[dict[str, str], Body()]) -> dict[str, str]:
        return body

    app.add_route("/upload", POST, ["POST"])
    content = app.openapi()["paths"]["/upload"]["post"]["requestBody"]["content"]
    assert set(content) == {"application/json", "application/x-www-form-urlencoded"}


def test_import_is_optional_and_missing_parser_names_the_extra(monkeypatch, capsys):
    simulate_missing_packages(monkeypatch, "python_multipart")
    client = make_upload_client()
    response = client("POST", "/upload", headers=HEADERS, content=multipart())
    assert response.status_code == 500
    assert 'install "chano[multipart]"' in capsys.readouterr().err


@pytest.mark.parametrize(
    ("content", "headers", "message"),
    [
        (b"", {"content-type": "multipart/form-data"}, "boundary"),
        (b"", {"content-type": 'multipart/form-data; boundary="a "'}, "boundary"),
        (b"invalid", HEADERS, "Malformed multipart"),
        (field("file", b"test", b'; filename="x"'), HEADERS, "Incomplete multipart"),
        (multipart(field("text", b"\xff")), HEADERS, "UTF-8"),
        (
            multipart(
                field(
                    "file",
                    b"x",
                    b'; filename="x"\r\nContent-Type: Multipart/mixed; boundary=b',
                )
            ),
            HEADERS,
            "Nested multipart",
        ),
        (
            multipart(
                field(
                    "file",
                    b"SGVsbG8=",
                    b'; filename="x"\r\nContent-Transfer-Encoding: base64',
                )
            ),
            HEADERS,
            "Content-Transfer-Encoding",
        ),
    ],
)
def test_invalid_multipart_returns_validation_errors(content, headers, message):
    response = make_upload_client()("POST", "/upload", headers=headers, content=content)
    assert response.status_code == 422, response.text
    assert message in response.json()["detail"][0]["msg"]


def test_limits_bound_streamed_body_part_count_and_header_bytes():
    normal = field("file", b"x", b'; filename="file.txt"')
    raw = multipart(normal)

    async def stream():
        yield raw[:20]
        yield raw[20:]
        pytest.fail("the body decoder read past its byte limit")

    def post(decoder, content):
        return make_upload_client(decoder)(
            "POST", "/upload", headers=HEADERS, content=content
        )

    assert post(MultipartBodyDecoder(max_body_bytes=len(raw)), raw).status_code == 200
    assert post(MultipartBodyDecoder(max_body_bytes=30), stream()).status_code == 422
    assert (
        post(MultipartBodyDecoder(max_parts=1), multipart(normal, normal)).status_code
        == 422
    )
    padded = normal.replace(
        b"Content-Disposition: ", b"Content-Disposition:" + b" " * 40
    )
    limit = len(normal.split(CRLF)[1]) + len(CRLF)
    assert post(MultipartBodyDecoder(max_header_bytes=limit), raw).status_code == 200
    assert (
        post(
            MultipartBodyDecoder(max_header_bytes=limit), multipart(padded)
        ).status_code
        == 422
    )


@given(payload=st.binary(max_size=8192))
@example(payload=bytes(range(256)))
@example(
    payload=b"From: sender@example.org\r\n\r\nA message.\n--upload-fixture\r\n"
    b"Still part of the email."
)
def test_file_bytes_round_trip_unchanged(payload):
    response = make_upload_client()(
        "POST",
        "/upload",
        headers=HEADERS,
        content=multipart(
            field(
                "file",
                payload,
                b'; filename="C:\\fakepath\\secret.txt"\r\nContent-Type: message/rfc822'
                b"\r\nContent-Transfer-Encoding: 8bit",
            )
        ),
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["filename"] == r"C:\fakepath\secret.txt"
    assert result["content_type"] == "message/rfc822"
    assert b64decode(result["content"]) == payload
