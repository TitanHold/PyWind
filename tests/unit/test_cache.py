"""Unit tests for pywind.cache incremental cache and shared scan contracts."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import sys
import tempfile
from dataclasses import FrozenInstanceError, fields
from pathlib import Path
from typing import Any

import pytest

import pywind.cache as cache_mod
from pywind.cache import (
    CACHE_SCHEMA_VERSION,
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_FILENAME,
    CandidateCache,
    DynamicPatternFinding,
    ElementClasses,
    FileScanResult,
    ScanResult,
    compute_blake2b,
)
from pywind.errors import ConfigError


class _BadPathLike:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def __fspath__(self) -> str:
        raise self._exc


class _BytesPathLike:
    def __fspath__(self) -> bytes:
        return b"cache"


def _make_result(
    path: Path,
    *,
    candidates: frozenset[str] = frozenset({"flex", "p-4"}),
    elements: tuple[ElementClasses, ...] = (),
    findings: tuple[DynamicPatternFinding, ...] = (),
    mtime_ns: int = 1_700_000_000_000_000_000,
    size: int = 42,
    blake2b: str | None = None,
) -> FileScanResult:
    digest = compute_blake2b(b"content") if blake2b is None else blake2b
    return FileScanResult(
        path=path,
        candidates=candidates,
        elements=elements,
        dynamic_findings=findings,
        mtime_ns=mtime_ns,
        size=size,
        blake2b=digest,
    )


def _valid_payload(
    *,
    root_mode: str = "relative",
    entries: dict[str, Any] | None = None,
    schema_version: Any = CACHE_SCHEMA_VERSION,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "path_mode": root_mode,
        "entries": {} if entries is None else entries,
    }


def _valid_entry(
    path_str: str = "templates/index.html",
    *,
    mtime_ns: Any = 100,
    size: Any = 20,
    blake2b: Any = "0" * 128,
    candidates: Any = None,
    elements: Any = None,
    dynamic_findings: Any = None,
) -> dict[str, Any]:
    return {
        "blake2b": blake2b,
        "candidates": ["bg-white", "flex"] if candidates is None else candidates,
        "dynamic_findings": (
            [
                {
                    "column": 5,
                    "line": 2,
                    "path": path_str,
                    "reason": "dynamic",
                    "snippet": 'f"bg-{c}-500"',
                }
            ]
            if dynamic_findings is None
            else dynamic_findings
        ),
        "elements": (
            [
                {
                    "classes": ["flex", "bg-white"],
                    "line": 1,
                    "path": path_str,
                    "source_kind": "html",
                }
            ]
            if elements is None
            else elements
        ),
        "mtime_ns": mtime_ns,
        "size": size,
    }


def _write_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Dataclass contracts, exports & digest helper
# ---------------------------------------------------------------------------


def test_exports_and_constants() -> None:
    expected = [
        "CACHE_SCHEMA_VERSION",
        "DEFAULT_CACHE_DIR",
        "DEFAULT_CACHE_FILENAME",
        "CandidateCache",
        "DynamicPatternFinding",
        "ElementClasses",
        "FileScanResult",
        "ScanResult",
        "compute_blake2b",
    ]
    assert cache_mod.__all__ == expected
    assert CACHE_SCHEMA_VERSION == 1
    assert DEFAULT_CACHE_DIR == ".pywind_cache"
    assert DEFAULT_CACHE_FILENAME == "candidates.json"
    assert "pickle" not in sys.modules or cache_mod.__dict__.get("pickle") is None


def test_dataclass_contracts() -> None:
    assert [f.name for f in fields(DynamicPatternFinding)] == [
        "path",
        "line",
        "column",
        "snippet",
        "reason",
    ]
    assert [f.name for f in fields(ElementClasses)] == [
        "path",
        "line",
        "classes",
        "source_kind",
    ]
    assert [f.name for f in fields(FileScanResult)] == [
        "path",
        "candidates",
        "elements",
        "dynamic_findings",
        "mtime_ns",
        "size",
        "blake2b",
    ]
    assert [f.name for f in fields(ScanResult)] == [
        "candidates",
        "elements",
        "dynamic_findings",
        "files_scanned",
        "files_cached",
        "file_results",
    ]

    p = Path("index.html")
    finding = DynamicPatternFinding(p, 1, 2, "snip", "reason")
    elem = ElementClasses(p, 1, ("flex", "p-4"), "html")
    fres = _make_result(p, elements=(elem,), findings=(finding,))
    assert hash(finding) == hash(DynamicPatternFinding(p, 1, 2, "snip", "reason"))
    assert hash(elem) == hash(ElementClasses(p, 1, ("flex", "p-4"), "html"))
    assert hash(fres) == hash(_make_result(p, elements=(elem,), findings=(finding,)))

    with pytest.raises(FrozenInstanceError):
        finding.line = 9  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        elem.source_kind = "py"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        fres.size = 99  # type: ignore[misc]

    sres = ScanResult(frozenset({"flex"}), (elem,), (finding,), 1, 0, {"index.html": fres})
    sres.files_cached = 1
    assert sres.files_cached == 1
    with pytest.raises(AttributeError):
        sres.unknown_field = True  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"flex p-4 bg-teal-700",
        "héllo wörld 🚀".encode(),
        b"\x00\x01\xfe\xff" * 16,
    ],
)
def test_compute_blake2b_matches_stdlib(payload: bytes) -> None:
    expected = hashlib.blake2b(payload).hexdigest()
    actual = compute_blake2b(payload)
    assert actual == expected
    assert CandidateCache.compute_blake2b(payload) == expected
    assert len(actual) == 128
    assert actual == actual.lower()


def test_compute_blake2b_distinct_inputs() -> None:
    assert compute_blake2b(b"a") != compute_blake2b(b"b")


# ---------------------------------------------------------------------------
# 2. In-memory mode, construction & path validation
# ---------------------------------------------------------------------------


def test_in_memory_cache_mode(tmp_path: Path) -> None:
    mem = CandidateCache()
    assert mem.cache_dir is None
    assert mem.cache_path is None
    assert mem.root is None
    assert len(mem) == 0

    fpath = tmp_path / "a.html"
    res = _make_result(fpath)
    mem.put(res)
    assert len(mem) == 1
    mem.save()
    mem.load()
    assert mem.get(fpath, res.mtime_ns, res.size) is not None

    mem_rooted = CandidateCache(cache_dir=None, root=tmp_path)
    assert mem_rooted.cache_dir is None
    assert mem_rooted.cache_path is None
    assert mem_rooted.root == tmp_path.resolve()
    mem_rooted.put(res)
    mem_rooted.save()
    mem_rooted.load()
    assert len(mem_rooted) == 1
    with pytest.raises(ConfigError, match="escapes"):
        mem_rooted.get(tmp_path.parent / "escape.html", res.mtime_ns, res.size)


def test_construction_paths_and_lazy_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "proj"
    root.mkdir()
    c_rel = CandidateCache(".my_cache", root=root, filename="scan.json")
    assert c_rel.cache_dir == (root / ".my_cache").resolve()
    assert c_rel.cache_path == (root / ".my_cache" / "scan.json").resolve()
    assert c_rel.root == root.resolve()
    assert not (root / ".my_cache").exists()

    c_rel.load()
    assert not (root / ".my_cache").exists()

    c_abs = CandidateCache(tmp_path / "ext_cache")
    assert c_abs.root is None
    assert c_abs.cache_dir == (tmp_path / "ext_cache").resolve()
    assert c_abs.cache_path == (tmp_path / "ext_cache" / DEFAULT_CACHE_FILENAME).resolve()


@pytest.mark.parametrize(
    "bad_name",
    ["", "   ", ".", "..", "a/b.json", "a\\b.json", "bad\x00.json", "C:x.json"],
)
def test_invalid_filename_rejected(bad_name: str) -> None:
    with pytest.raises(ConfigError):
        CandidateCache(filename=bad_name)


def test_non_str_filename_rejected() -> None:
    with pytest.raises(ConfigError, match="str"):
        CandidateCache(filename=123)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_dir",
    ["", "   ", "dir\x00name", _BytesPathLike(), _BadPathLike(ValueError("boom"))],
)
def test_invalid_cache_dir_or_root_rejected(bad_dir: Any) -> None:
    with pytest.raises(ConfigError):
        CandidateCache(cache_dir=bad_dir)
    with pytest.raises(ConfigError):
        CandidateCache(root=bad_dir)


def test_cache_dir_escaping_root_and_file_root_rejected(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    with pytest.raises(ConfigError):
        CandidateCache("../outside", root=root)
    with pytest.raises(ConfigError):
        CandidateCache(outside, root=root)
    link = root / "cache_link"
    link.symlink_to(outside)
    with pytest.raises(ConfigError):
        CandidateCache(link, root=root)

    file_root = tmp_path / "not_a_dir.txt"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError, match="directory"):
        CandidateCache(root=file_root)


# ---------------------------------------------------------------------------
# 3. Operations: get, get_by_digest, put, invalidate, clear
# ---------------------------------------------------------------------------


def test_get_put_digest_invalidate_clear(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    cache = CandidateCache(root / ".pywind_cache", root=root)

    a = root / "templates" / "a.html"
    b = root / "templates" / "b.html"
    c = root / "templates" / "c.html"
    d1 = compute_blake2b(b"same")
    d2 = compute_blake2b(b"different")

    assert cache.get(a, 10, 4) is None
    assert cache.get_by_digest("") is None
    assert cache.get_by_digest(d1) is None

    res_a = _make_result(a, mtime_ns=0, size=0, blake2b=d1)
    res_b = _make_result(b, mtime_ns=20, size=4, blake2b=d1)
    cache.put(res_a)
    cache.put(res_b)
    assert len(cache) == 2

    # Stat hit and misses.
    assert cache.get(a, 0, 0) == res_a
    assert cache.get(a, 1, 0) is None
    assert cache.get(a, 0, 1) is None
    assert cache.get(a, -1, 0) is None
    assert cache.get(a, True, 0) is None  # bool rejected as int
    assert cache.get(a, 0, False) is None

    # Digest hit with and without path.
    assert cache.get_by_digest(d1, path=a) == res_a
    assert cache.get_by_digest(d1, path=b) == res_b
    assert cache.get_by_digest(d1, path=c) is None
    assert cache.get_by_digest(d1) == res_a  # deterministic min key

    # Overwriting a with a new digest leaves b indexed under d1.
    res_a2 = _make_result(a, mtime_ns=30, size=9, blake2b=d2)
    cache.put(res_a2)
    assert cache.get_by_digest(d1) == res_b
    assert cache.get_by_digest(d2, path=a) == res_a2

    # Overwriting a again when d2 bucket becomes empty removes old bucket cleanly.
    res_a3 = _make_result(a, mtime_ns=40, size=4, blake2b=d1)
    cache.put(res_a3)
    assert cache.get_by_digest(d2) is None

    # Invalidating a leaves b under d1; invalidating missing returns False.
    assert cache.invalidate(a) is True
    assert cache.invalidate(a) is False
    assert cache.get_by_digest(d1) == res_b
    assert cache.invalidate(b) is True
    assert cache.get_by_digest(d1) is None

    # clear() drops in-memory entries without touching disk file.
    cache.put(res_a3)
    cache.save()
    assert cache.cache_path is not None
    assert cache.cache_path.is_file()
    cache.clear()
    assert len(cache) == 0
    assert cache.cache_path.is_file()
    cache.save()
    reloaded = CandidateCache(root / ".pywind_cache", root=root)
    reloaded.load()
    assert len(reloaded) == 0


def test_put_validation_errors(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    cache = CandidateCache(root / ".pywind_cache", root=root)
    valid_path = root / "a.html"

    with pytest.raises(ValueError, match="non-negative"):
        cache.put(_make_result(valid_path, mtime_ns=-1))
    with pytest.raises(ValueError, match="non-negative"):
        cache.put(_make_result(valid_path, size=True))  # type: ignore[arg-type]
    for bad_digest in ("", "ZZZZ", "ABC", "deadbeef", "a" * 127, "a" * 129):
        with pytest.raises(ValueError, match="Invalid BLAKE2b"):
            cache.put(_make_result(valid_path, blake2b=bad_digest))

    with pytest.raises(ValueError, match="Invalid candidate"):
        cache.put(_make_result(valid_path, candidates=frozenset({"flex\x00bad"})))
    with pytest.raises(ValueError, match="line"):
        cache.put(
            _make_result(valid_path, elements=(ElementClasses(valid_path, -1, ("flex",), "html"),))
        )
    with pytest.raises(ValueError, match="line"):
        cache.put(
            _make_result(
                valid_path,
                elements=(ElementClasses(valid_path, True, ("flex",), "html"),),  # type: ignore[arg-type]
            )
        )
    with pytest.raises(ValueError, match="source_kind"):
        cache.put(
            _make_result(
                valid_path, elements=(ElementClasses(valid_path, 1, ("flex",), "ht\x00ml"),)
            )
        )
    with pytest.raises(ValueError, match="class string"):
        cache.put(
            _make_result(
                valid_path, elements=(ElementClasses(valid_path, 1, ("fl\x00ex",), "html"),)
            )
        )
    with pytest.raises(ValueError, match="line and column"):
        cache.put(
            _make_result(
                valid_path,
                findings=(DynamicPatternFinding(valid_path, True, 1, "s", "r"),),  # type: ignore[arg-type]
            )
        )
    with pytest.raises(ValueError, match="line and column"):
        cache.put(
            _make_result(valid_path, findings=(DynamicPatternFinding(valid_path, 1, -1, "s", "r"),))
        )
    with pytest.raises(ValueError, match="snippet"):
        cache.put(
            _make_result(
                valid_path, findings=(DynamicPatternFinding(valid_path, 1, 1, "s\x00", "r"),)
            )
        )
    with pytest.raises(ValueError, match="reason"):
        cache.put(
            _make_result(
                valid_path, findings=(DynamicPatternFinding(valid_path, 1, 1, "s", "r\x00"),)
            )
        )

    outside = tmp_path / "outside.html"
    with pytest.raises(ConfigError):
        cache.put(_make_result(outside))
    bad_elem = ElementClasses(outside, 1, ("flex",), "html")
    with pytest.raises(ConfigError):
        cache.put(_make_result(valid_path, elements=(bad_elem,)))
    bad_find = DynamicPatternFinding(outside, 1, 1, "s", "r")
    with pytest.raises(ConfigError):
        cache.put(_make_result(valid_path, findings=(bad_find,)))


# ---------------------------------------------------------------------------
# 4. Persistence, determinism & atomic writes
# ---------------------------------------------------------------------------


def test_roundtrip_rooted_relocation_and_determinism(tmp_path: Path) -> None:
    root1 = tmp_path / "proj1"
    root2 = tmp_path / "proj2"
    root1.mkdir()
    root2.mkdir()

    a = root1 / "templates" / "a.html"
    b = root1 / "templates" / "z.html"
    elem = ElementClasses(a, 3, ("flex", "bg-white"), "html")
    finding = DynamicPatternFinding(a, 7, 12, 'f"bg-{color}-500"', "dynamic")
    res_a = _make_result(
        a,
        candidates=frozenset({"bg-white", "flex", "p-4"}),
        elements=(elem,),
        findings=(finding,),
        blake2b=compute_blake2b(b"entry-a"),
    )
    res_b = _make_result(b, candidates=frozenset({"text-sm"}), blake2b=compute_blake2b(b"entry-b"))

    c1 = CandidateCache(".pywind_cache", root=root1)
    c1.put(res_b)
    c1.put(res_a)
    c1.save()

    c2 = CandidateCache(".pywind_cache", root=root1)
    c2.put(res_a)
    c2.put(res_b)
    c2.save()

    assert c1.cache_path is not None
    raw = c1.cache_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    parsed = json.loads(raw.decode("utf-8"))
    assert set(parsed) == {"schema_version", "path_mode", "entries"}
    assert parsed["schema_version"] == 1
    assert parsed["path_mode"] == "relative"
    assert str(root1) not in raw.decode("utf-8")
    assert parsed["entries"]["templates/a.html"]["candidates"] == ["bg-white", "flex", "p-4"]

    # Copy cache JSON into relocated root2 and reload cleanly.
    c_reloc = CandidateCache(".pywind_cache", root=root2)
    assert c_reloc.cache_path is not None
    c_reloc.cache_path.parent.mkdir(parents=True)
    c_reloc.cache_path.write_bytes(raw)
    c_reloc.load()
    loaded_a = c_reloc.get(root2 / "templates" / "a.html", res_a.mtime_ns, res_a.size)
    assert loaded_a is not None
    assert loaded_a.path == (root2 / "templates" / "a.html").resolve()
    assert loaded_a.elements[0].path == (root2 / "templates" / "a.html").resolve()
    assert loaded_a.dynamic_findings[0].path == (root2 / "templates" / "a.html").resolve()

    # Exact insertion-order determinism.
    raw2 = c2.cache_path.read_bytes() if c2.cache_path is not None else b""
    assert raw == raw2


def test_roundtrip_absolute_mode(tmp_path: Path) -> None:
    cache_dir = tmp_path / "abs_cache"
    target = tmp_path / "src" / "page.html"
    elem = ElementClasses(target, 2, ("grid", "gap-4"), "html")
    finding = DynamicPatternFinding(target, 4, 8, "bg-{{ c }}", "dynamic")
    res = _make_result(target, elements=(elem,), findings=(finding,))

    c = CandidateCache(cache_dir)
    c.put(res)
    c.save()
    assert c.cache_path is not None
    parsed = json.loads(c.cache_path.read_text(encoding="utf-8"))
    assert parsed["path_mode"] == "absolute"

    c_re = CandidateCache(cache_dir)
    c_re.load()
    assert c_re.get(target, res.mtime_ns, res.size) == res


def test_atomic_save_failure_preserves_prior_cache_and_cleans_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / ".pywind_cache"
    target = tmp_path / "index.html"
    res1 = _make_result(target, candidates=frozenset({"p-2"}))
    res2 = _make_result(target, candidates=frozenset({"p-6"}))

    cache = CandidateCache(cache_dir)
    cache.put(res1)
    cache.save()
    assert cache.cache_path is not None
    before = cache.cache_path.read_bytes()

    def _boom_replace(src: Any, dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", _boom_replace)
    cache.put(res2)
    with pytest.raises(OSError, match="disk full"):
        cache.save()

    assert cache.cache_path.read_bytes() == before
    assert list(cache_dir.glob("*.tmp")) == []


def test_atomic_save_temp_write_failure_cleans_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / ".pywind_cache"
    cache = CandidateCache(cache_dir)
    cache.put(_make_result(tmp_path / "a.html"))

    orig_ntf = tempfile.NamedTemporaryFile

    class _FailingTemp:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._inner = orig_ntf(*args, **kwargs)
            self.name = self._inner.name

        def __enter__(self) -> _FailingTemp:
            return self

        def write(self, data: bytes) -> int:
            raise OSError("write failed")

        def flush(self) -> None:
            self._inner.flush()

        def __exit__(self, *args: Any) -> None:
            self._inner.close()

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _FailingTemp)
    with pytest.raises(OSError, match="write failed"):
        cache.save()
    assert list(cache_dir.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 5. Corrupt & hostile JSON / filesystem recovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b"",
        b"   \n\t ",
        b"{bad json",
        b'{"schema_version":1,"path_mode":"relative","entries":{}} trailing',
        b"\xff\xfe",
        b'\xef\xbb\xbf{"schema_version":1,"path_mode":"relative","entries":{}}',
        b"[]",
        b'"str"',
        b"123",
        b"true",
        b"null",
        b'{"schema_version":1,"path_mode":"relative","entries":{},"extra":1}',
        b'{"schema_version":0,"path_mode":"relative","entries":{}}',
        b'{"schema_version":2,"path_mode":"relative","entries":{}}',
        b'{"schema_version":"1","path_mode":"relative","entries":{}}',
        b'{"schema_version":true,"path_mode":"relative","entries":{}}',
        b'{"schema_version":1.0,"path_mode":"relative","entries":{}}',
        b'{"schema_version":1,"path_mode":"absolute","entries":{}}',
        b'{"schema_version":1,"path_mode":"relative","entries":[]}',
        b'{"schema_version":1,"path_mode":"relative","entries":{"a.html":{}}}',
        b'{"schema_version":NaN,"path_mode":"relative","entries":{}}',
        b'{"schema_version":Infinity,"path_mode":"relative","entries":{}}',
        b'{"schema_version":-Infinity,"path_mode":"relative","entries":{}}',
        ("{" + '"x":' * 2500 + "1" + "}" * 2500).encode(),
        ("[" * 2500 + "]" * 2500).encode(),
        (
            '{"schema_version":1,"path_mode":"relative","entries":{"a.html":{"mtime_ns":'
            + "9" * 5000
            + ',"size":0,"blake2b":"'
            + "a" * 128
            + '","candidates":[],"elements":[],"dynamic_findings":[]}}}'
        ).encode(),
    ],
)
def test_corrupt_cache_bytes_recover_cleanly(tmp_path: Path, raw_bytes: bytes) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    cache = CandidateCache(".pywind_cache", root=root)
    assert cache.cache_path is not None
    cache.cache_path.parent.mkdir(parents=True)
    cache.cache_path.write_bytes(raw_bytes)
    cache.put(_make_result(root / "seed.html"))
    cache.load()
    assert len(cache) == 0

    # Recovery allows saving fresh valid BOM-free JSON afterward.
    cache.put(_make_result(root / "fresh.html"))
    cache.save()
    saved = cache.cache_path.read_bytes()
    assert not saved.startswith(b"\xef\xbb\xbf")
    assert json.loads(saved)["entries"]["fresh.html"]


@pytest.mark.parametrize(
    ("key", "entry"),
    [
        ("../../etc/passwd", _valid_entry()),
        ("/etc/passwd", _valid_entry()),
        ("C:\\win.ini", _valid_entry()),
        ("..\\escape.html", _valid_entry()),
        ("", _valid_entry()),
        ("   ", _valid_entry()),
        ("a\x00.html", _valid_entry()),
        ("a.html", _valid_entry(mtime_ns=-1)),
        ("a.html", _valid_entry(mtime_ns=True)),
        ("a.html", _valid_entry(size=-1)),
        ("a.html", _valid_entry(blake2b="")),
        ("a.html", _valid_entry(blake2b="BADHEX")),
        ("a.html", _valid_entry(blake2b="deadbeef")),
        ("a.html", _valid_entry(blake2b="a" * 127)),
        ("a.html", _valid_entry(blake2b="a" * 129)),
        ("C:/win.ini", _valid_entry()),
        ("C:..\\escape.html", _valid_entry()),
        ("C:../escape.html", _valid_entry()),
        ("a.html", _valid_entry(candidates="not-a-list")),
        ("a.html", _valid_entry(candidates=["bad\x00tok"])),
        ("a.html", _valid_entry(candidates=[123])),
        ("a.html", _valid_entry(elements="not-a-list")),
        ("a.html", _valid_entry(elements=[{"path": "a.html"}])),
        (
            "a.html",
            _valid_entry(
                elements=[{"path": "../x", "line": 1, "classes": [], "source_kind": "html"}]
            ),
        ),
        (
            "a.html",
            _valid_entry(
                elements=[{"path": "a.html", "line": True, "classes": [], "source_kind": "html"}]
            ),
        ),
        ("a.html", _valid_entry(dynamic_findings="not-a-list")),
        ("a.html", _valid_entry(dynamic_findings=[{"path": "a.html"}])),
        (
            "a.html",
            _valid_entry(
                dynamic_findings=[
                    {"path": "a.html", "line": 1, "column": -1, "snippet": "s", "reason": "r"}
                ]
            ),
        ),
        (
            "a.html",
            _valid_entry(
                dynamic_findings=[
                    {"path": "a.html", "line": 1, "column": 1, "snippet": "a\x00b", "reason": "r"}
                ]
            ),
        ),
    ],
)
def test_hostile_schema_entries_reset_cache(
    tmp_path: Path, key: str, entry: dict[str, Any]
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    cache = CandidateCache(".pywind_cache", root=root)
    assert cache.cache_path is not None
    _write_json_file(cache.cache_path, _valid_payload(entries={key: entry}))
    cache.load()
    assert len(cache) == 0


def test_hostile_absolute_mode_paths_reset_cache(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache = CandidateCache(cache_dir)
    assert cache.cache_path is not None
    for bad_key in ("relative.html", "C:\\win.ini", "\\\\server\\share\\x", "/a\\..\\b", "/a/../b"):
        _write_json_file(
            cache.cache_path,
            _valid_payload(root_mode="absolute", entries={bad_key: _valid_entry(bad_key)}),
        )
        cache.load()
        assert len(cache) == 0


def test_external_symlink_and_leaf_symlink_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "secret.json"
    secret.write_text('{"schema_version":1,"path_mode":"relative","entries":{}}', encoding="utf-8")

    # Entry replaced by external symlink -> load() resets cleanly.
    cache = CandidateCache(".pywind_cache", root=root)
    link_file = root / "leak.html"
    link_file.symlink_to(secret)
    assert cache.cache_path is not None
    _write_json_file(
        cache.cache_path, _valid_payload(entries={"leak.html": _valid_entry("leak.html")})
    )
    cache.load()
    assert len(cache) == 0

    # Leaf symlink at cache_path -> load() and save() raise ConfigError without touching target.
    cache.cache_path.unlink()
    cache.cache_path.symlink_to(secret)
    with pytest.raises(ConfigError, match="symlink"):
        cache.load()
    with pytest.raises(ConfigError, match="symlink"):
        cache.save()
    assert secret.exists()

    # Broken leaf symlink also raises ConfigError.
    cache.cache_path.unlink()
    cache.cache_path.symlink_to(outside / "missing.json")
    with pytest.raises(ConfigError, match="symlink"):
        cache.load()
    with pytest.raises(ConfigError, match="symlink"):
        cache.save()

    # cache_dir swapped for external symlink after __init__ -> load() and save() raise ConfigError.
    cache_dir_path = root / ".pywind_cache"
    cache.cache_path.unlink()
    cache_dir_path.rmdir()
    cache_dir_path.symlink_to(outside)
    with pytest.raises(ConfigError):
        cache.load()
    with pytest.raises(ConfigError):
        cache.save()


def test_special_files_oversized_and_os_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    cache_dir = root / ".pywind_cache"
    cache = CandidateCache(cache_dir, root=root)
    assert cache.cache_path is not None

    # cache_dir is a regular file.
    cache_dir.write_text("not a dir", encoding="utf-8")
    cache.load()
    assert len(cache) == 0
    with pytest.raises(ConfigError, match="not a directory"):
        cache.save()
    cache_dir.unlink()

    # cache_path is a directory.
    cache.cache_path.mkdir(parents=True)
    cache.load()
    assert len(cache) == 0
    with pytest.raises(ConfigError, match="not a regular file"):
        cache.save()
    cache.cache_path.rmdir()

    # FIFO never blocks load().
    if hasattr(os, "mkfifo"):
        os.mkfifo(cache.cache_path)
        cache.load()
        assert len(cache) == 0
        cache.cache_path.unlink()

    # ELOOP from os.lstat and os.open raises ConfigError.
    _write_json_file(cache.cache_path, _valid_payload())
    orig_lstat = os.lstat

    def _eloop_lstat(path: Any) -> Any:
        if Path(path) == cache.cache_path:
            raise OSError(errno.ELOOP, "too many levels of symbolic links")
        return orig_lstat(path)

    monkeypatch.setattr(os, "lstat", _eloop_lstat)
    with pytest.raises(ConfigError, match="symlink"):
        cache.load()

    monkeypatch.setattr(os, "lstat", orig_lstat)
    orig_open = os.open

    def _eloop_open(path: Any, flags: int, *args: Any) -> int:
        if Path(path) == cache.cache_path:
            raise OSError(errno.ELOOP, "too many levels of symbolic links")
        return orig_open(path, flags, *args)

    monkeypatch.setattr(os, "open", _eloop_open)
    with pytest.raises(ConfigError, match="symlink"):
        cache.load()

    # PermissionError on os.lstat and os.open resets cleanly.
    def _perm_lstat(path: Any) -> Any:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "open", orig_open)
    monkeypatch.setattr(os, "lstat", _perm_lstat)
    cache.put(_make_result(root / "seed.html"))
    cache.load()
    assert len(cache) == 0

    monkeypatch.setattr(os, "lstat", orig_lstat)

    def _perm_open(path: Any, flags: int, *args: Any) -> int:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "open", _perm_open)
    cache.load()
    assert len(cache) == 0

    # Oversized file check via monkeypatched fstat and _MAX_CACHE_BYTES.
    monkeypatch.setattr(os, "open", orig_open)
    orig_fstat = os.fstat

    class _FakeStat:
        st_mode = stat.S_IFREG | 0o600
        st_size = cache_mod._MAX_CACHE_BYTES + 1

    monkeypatch.setattr(os, "fstat", lambda fd: _FakeStat())
    cache.load()
    assert len(cache) == 0

    # Growth between fstat and read caught by len(raw_bytes) > _MAX_CACHE_BYTES.
    class _SmallStat:
        st_mode = stat.S_IFREG | 0o600
        st_size = 5

    monkeypatch.setattr(os, "fstat", lambda fd: _SmallStat())
    monkeypatch.setattr(cache_mod, "_MAX_CACHE_BYTES", 10)
    cache.cache_path.write_bytes(b"0123456789012345")
    cache.load()
    assert len(cache) == 0
    monkeypatch.setattr(os, "fstat", orig_fstat)


def test_save_symlink_race_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    cache = CandidateCache(".pywind_cache", root=root)
    cache.put(_make_result(root / "a.html"))
    assert cache.cache_path is not None

    orig_ntf = tempfile.NamedTemporaryFile

    class _RaceTemp:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._inner = orig_ntf(*args, **kwargs)
            self.name = self._inner.name

        def __enter__(self) -> _RaceTemp:
            return self

        def write(self, data: bytes) -> int:
            return self._inner.write(data)

        def flush(self) -> None:
            self._inner.flush()

        def __exit__(self, *args: Any) -> None:
            self._inner.close()
            assert cache.cache_path is not None
            cache.cache_path.symlink_to(outside / "victim")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _RaceTemp)
    with pytest.raises(ConfigError, match="symlink"):
        cache.save()
    assert cache.cache_dir is not None
    assert list(cache.cache_dir.glob("*.tmp")) == []


def test_posix_root_colon_roundtrip_and_duplicate_keys_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    colon_file = root / "a:b.html"
    res = _make_result(colon_file, candidates=frozenset({"colon-root"}))
    c1 = CandidateCache(".pywind_cache", root=root)
    c1.put(res)
    c1.save()

    c2 = CandidateCache(".pywind_cache", root=root)
    c2.load()
    assert len(c2) == 1
    loaded = c2.get(colon_file, res.mtime_ns, res.size)
    assert loaded is not None
    assert loaded.candidates == frozenset({"colon-root"})

    # Windows rejects all ^[A-Za-z]: keys in relative mode.
    monkeypatch.setattr(cache_mod.os, "name", "nt")
    assert cache_mod._validate_cached_path("a:b.html", root) is None
    assert cache_mod._validate_cached_path("C:foo.html", root) is None
    monkeypatch.undo()

    # Duplicate normalized keys in candidates.json reset cleanly instead of corrupting _by_digest.
    d1 = "1" * 128
    d2 = "2" * 128
    assert c2.cache_path is not None
    _write_json_file(
        c2.cache_path,
        _valid_payload(
            entries={
                "templates/ok.html": _valid_entry("templates/ok.html", blake2b=d1),
                "./templates/ok.html": _valid_entry("templates/ok.html", blake2b=d2),
            }
        ),
    )
    c2.load()
    assert len(c2) == 0
    assert c2.get_by_digest(d1) is None
    assert c2.get_by_digest(d2) is None


def test_digest_for_kind_and_cross_item_paths(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    a_py = root / "a.py"
    b_html = root / "b.html"
    other = root / "other.html"
    digest = compute_blake2b(b"same")

    cache = CandidateCache(".pywind_cache", root=root)
    res_py = _make_result(
        a_py,
        blake2b=digest,
        elements=(ElementClasses(other, 1, ("flex",), "py"),),
        findings=(DynamicPatternFinding(other, 1, 1, "s", "r"),),
    )
    res_html = _make_result(
        b_html,
        blake2b=digest,
        elements=(
            ElementClasses(other, 1, ("grid",), "html"),
            ElementClasses(other, 2, ("p-4",), "html"),
        ),
    )
    cache.put(res_py)
    cache._put_validated("b.html", res_html)
    assert cache._find_by_digest_for_kind(
        digest, lambda p: p.suffix.lstrip("."), "html"
    ) == cache.get(b_html, res_html.mtime_ns, res_html.size)
    assert cache._find_by_digest_for_kind(digest, lambda p: p.suffix.lstrip("."), "svg") is None
    cache.save()

    reloaded = CandidateCache(".pywind_cache", root=root)
    reloaded.load()
    assert len(reloaded) == 2
    loaded_b = reloaded.get(b_html, res_html.mtime_ns, res_html.size)
    assert loaded_b is not None
    assert loaded_b.elements[0].path == other.resolve()


def test_invalid_filename_drive_prefix_on_nt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_mod.os, "name", "nt")
    with pytest.raises(ConfigError, match="drive prefix"):
        CandidateCache(filename="C:x.json")


def test_duplicate_exact_json_keys_reset_cache(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    src = root / "a.html"
    src.write_text('<div class="p-4"></div>', encoding="utf-8")
    cache = CandidateCache(".pywind_cache", root=root)
    assert cache.cache_path is not None
    cache.cache_dir.mkdir(parents=True, exist_ok=True)
    entry_json = json.dumps(_valid_entry("a.html"))
    dup_elem = json.dumps(
        _valid_entry(
            "a.html",
            elements=[{"path": "a.html", "line": 1, "classes": ["p-4"], "source_kind": "html"}],
        )
    ).replace('"line": 1,', '"line": 1, "line": 2,', 1)

    for payload in (
        f'{{"schema_version": 1, "path_mode": "relative", '
        f'"entries": {{"a.html": {entry_json}, "a.html": {entry_json}}}}}',
        '{"schema_version": 1, "schema_version": 1, "path_mode": "relative", "entries": {}}',
        f'{{"schema_version": 1, "path_mode": "relative", "entries": {{"a.html": {dup_elem}}}}}',
    ):
        cache.put(_make_result(src))
        assert len(cache) == 1
        cache.cache_path.write_text(payload, encoding="utf-8")
        cache.load()
        assert len(cache) == 0
