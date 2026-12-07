"""URL path templates and routing segment grammar."""

from __future__ import annotations

import keyword
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from chano._errors import ProjectError, ProjectTypeError

SegmentKind = Literal["group", "literal", "dynamic", "catchall"]

_LITERAL_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_PATH_PARAM = re.compile(r"\{([^{}:]+)(?::(path))?\}")


def _is_valid_module_part(part: str) -> bool:
    return (
        part.isidentifier()
        and not keyword.iskeyword(part)
        and not keyword.iskeyword(unicodedata.normalize("NFKC", part))
    )


@dataclass(frozen=True)
class SegmentSpec:
    """Resolved routing meaning of one directory or ``Boundary(segment=...)``."""

    kind: SegmentKind
    url_segment: str | None
    regex: str | None
    rank: int | None
    function_segment: str | None
    param_name: str | None = None


def parse_boundary_segment(segment: object) -> SegmentSpec:
    """Validate and parse ``Boundary(segment=...)``."""
    if not isinstance(segment, str):
        raise ProjectTypeError(
            f"invalid `segment` in Boundary: expected str or None, got {segment!r}"
        )
    if "{" in segment or "}" in segment:
        if (
            not segment.startswith("{")
            or not segment.endswith("}")
            or "{" in segment[1:-1]
            or "}" in segment[1:-1]
        ):
            raise ProjectError(
                f"invalid `segment` {segment!r}: partial-segment templates are "
                "not supported; use '{param}', '{param:path}', or a literal segment"
            )
        inner = segment[1:-1]
        if inner.endswith(":path"):
            param = inner[:-5]
            if not _is_valid_module_part(param):
                raise ProjectError(
                    f"invalid `segment` {segment!r}: parameter name {param!r} "
                    "must be a valid non-keyword Python identifier"
                )
            norm_param = unicodedata.normalize("NFKC", param)
            return SegmentSpec(
                kind="catchall",
                url_segment=f"{{{norm_param}:path}}",
                regex="(.+)",
                rank=2,
                function_segment=f"[...{norm_param}]",
                param_name=norm_param,
            )
        if ":" in inner:
            raise ProjectError(
                f"invalid `segment` {segment!r}: unsupported converter; "
                "only '{param}' and '{param:path}' are supported"
            )
        param = inner
        if not _is_valid_module_part(param):
            raise ProjectError(
                f"invalid `segment` {segment!r}: parameter name {param!r} "
                "must be a valid non-keyword Python identifier"
            )
        norm_param = unicodedata.normalize("NFKC", param)
        return SegmentSpec(
            kind="dynamic",
            url_segment=f"{{{norm_param}}}",
            regex="([^/]+)",
            rank=1,
            function_segment=f"[{norm_param}]",
            param_name=norm_param,
        )

    if segment in (".", "..") or not _LITERAL_SEGMENT_RE.fullmatch(segment):
        raise ProjectError(
            f"invalid `segment` {segment!r}: literal segments must match "
            "[A-Za-z0-9._~-]+ and must not be '.' or '..'"
        )
    return SegmentSpec(
        kind="literal",
        url_segment=segment,
        regex=re.escape(segment),
        rank=0,
        function_segment=segment,
    )


def _iter_path_params(path: str) -> Iterator[tuple[re.Match[str], str, bool]]:
    for match in _PATH_PARAM.finditer(path):
        raw_name = match[1]
        if not raw_name.isidentifier():
            continue
        name = unicodedata.normalize("NFKC", raw_name)
        yield match, name, match[2] is not None


def _compile_path(path: str) -> re.Pattern[str]:
    """``/items/{item_id}`` -> regex; ``{name:path}`` also matches slashes."""
    regex, position = "", 0
    for match, name, is_catchall in _iter_path_params(path):
        regex += re.escape(path[position : match.start()])
        regex += f"(?P<{name}>{'.+' if is_catchall else '[^/]+'})"
        position = match.end()
    return re.compile(regex + re.escape(path[position:]))
