from __future__ import annotations

import re
from dataclasses import dataclass
from email.message import Message
from inspect import signature

from chano.exceptions import RequestValidationError
from chano.requests import Request

MULTIPART = "multipart/form-data"
_BOUNDARY = re.compile(rb"[0-9A-Za-z'()+_,./:=? -]{0,69}[0-9A-Za-z'()+_,./:=?-]")


@dataclass(frozen=True, slots=True)
class Upload:
    """One buffered file part. Its filename and content type are untrusted."""

    filename: str | None = None
    content_type: str | None = None
    content: bytes = b""


def _invalid(reason: str) -> RequestValidationError:
    return RequestValidationError([{"loc": ["body"], "msg": reason}])


def _header_text(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.decode("latin-1")


class _Parts:
    def __init__(self, max_parts: int, max_header_bytes: int) -> None:
        self.max_parts = max_parts
        self.max_header_bytes = max_header_bytes
        self.parts: dict[str, list[str | Upload]] = {}
        self.count = 0
        self.ended = False
        self.header_bytes = 0
        self.headers: dict[bytes, bytes] = {}
        self.header_name = b""
        self.header_value = b""
        self.name = ""
        self.filename: str | None = None
        self.content_type: str | None = None
        self.chunks: list[bytes] = []

    def begin(self) -> None:
        self.count += 1
        if self.count > self.max_parts:
            raise _invalid("Too many multipart parts")
        self.header_bytes = 0
        self.headers.clear()
        self.chunks.clear()

    def header_field(self, data: bytes, start: int, end: int) -> None:
        # The parser receives the complete body in one write. Count the raw
        # line (including whitespace the parser omits from its value callback).
        remaining = self.max_header_bytes - self.header_bytes
        line_end = data.find(b"\r\n", end, start + remaining)
        if line_end < 0:
            raise _invalid("Invalid or oversized multipart headers")
        self.header_bytes += line_end + 2 - start
        self.header_name += data[start:end].lower()

    def header_value_chunk(self, data: bytes, start: int, end: int) -> None:
        self.header_value += data[start:end]

    def header_end(self) -> None:
        if self.header_name in self.headers:
            raise _invalid("Duplicate multipart header")
        self.headers[self.header_name] = self.header_value.strip(b" \t")
        self.header_name = self.header_value = b""

    def headers_finished(self) -> None:
        if self.headers.get(b"content-transfer-encoding", b"binary").lower() not in {
            b"7bit",
            b"8bit",
            b"binary",
        }:
            raise _invalid("Unsupported multipart Content-Transfer-Encoding")
        content_type = self.headers.get(b"content-type")
        if content_type and content_type.lower().startswith(b"multipart/"):
            raise _invalid("Nested multipart is not supported")
        self.content_type = (
            _header_text(content_type) if content_type is not None else None
        )

        # The multipart library's options helper strips drive paths from
        # filenames. Parse only the disposition header without that policy.
        message = Message()
        message["Content-Disposition"] = _header_text(
            self.headers.get(b"content-disposition", b"")
        )
        if message.get_content_disposition() != "form-data":
            raise _invalid("Expected a multipart form-data disposition")
        name = message.get_param("name", header="content-disposition")
        filename = message.get_param("filename", header="content-disposition")
        if not isinstance(name, str) or not name:
            raise _invalid("Multipart part has no field name")
        if filename is not None and not isinstance(filename, str):
            raise _invalid("Invalid multipart filename")
        self.name, self.filename = name, filename

    def data(self, data: bytes, start: int, end: int) -> None:
        self.chunks.append(data[start:end])

    def end_part(self) -> None:
        raw = b"".join(self.chunks)
        value: str | Upload
        if self.filename is not None:
            value = Upload(self.filename, self.content_type, raw)
        else:
            try:
                value = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise _invalid("Multipart text fields must be UTF-8") from None
        self.parts.setdefault(self.name, []).append(value)

    def end(self) -> None:
        self.ended = True


async def parse_multipart(
    request: Request, *, max_body_bytes: int, max_parts: int, max_header_bytes: int
) -> dict[str, list[str | Upload]]:
    try:
        from python_multipart import MultipartParser
        from python_multipart.exceptions import MultipartParseError
        from python_multipart.multipart import parse_options_header
    except ImportError as exc:
        raise RuntimeError(
            'MultipartBodyDecoder requires python-multipart; install "chano[multipart]"'
        ) from exc

    _, options = parse_options_header(request.headers.get("content-type"))
    boundary = options.get(b"boundary", b"")
    if not _BOUNDARY.fullmatch(boundary):
        raise _invalid("Missing or invalid multipart boundary")
    raw = await request.body(max_bytes=max_body_bytes)
    closing = b"--" + boundary + b"--"
    if raw == closing or raw.startswith(closing + b"\r\n"):
        return {}
    parts = _Parts(max_parts, max_header_bytes)
    try:
        parser_options = {}
        if "max_header_size" in signature(MultipartParser).parameters:
            parser_options = {
                "max_header_size": max_header_bytes,
                "max_header_count": max_header_bytes,
            }
        parser = MultipartParser(
            boundary,
            {
                "on_part_begin": parts.begin,
                "on_header_field": parts.header_field,
                "on_header_value": parts.header_value_chunk,
                "on_header_end": parts.header_end,
                "on_headers_finished": parts.headers_finished,
                "on_part_data": parts.data,
                "on_part_end": parts.end_part,
                "on_end": parts.end,
            },
            max_size=max_body_bytes,
            **parser_options,
        )
        parser.write(raw)
        parser.finalize()
    except MultipartParseError:
        raise _invalid("Malformed multipart body") from None
    if not parts.ended:
        raise _invalid("Incomplete multipart body")
    return parts.parts
