from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Patch:
    id: str
    source: str
    description: str
    target: Path
    sha256: str
    diff: Path
    enabled: bool
    compatible: dict[str, str]
    kind: str
    old: str | None
    new: str | None
    output: str | None
    arguments: list[str]
    post_sha256: str | None
    old_count: int | None = None
    replacements: list[dict[str, Any]] | None = None
    inner: str | None = None
    env: dict[str, str] | None = None
    start_options: list[str] | None = None
    sha256_alt: list[str] | None = None
    post_sha256_alt: list[str] | None = None
    signature: str | None = None
    file: Path | None = None
    bytes: int | None = None
    upsert: bool = False

    @classmethod
    def from_json(cls, value: dict[str, Any], manifest_dir: Path) -> "Patch":
        required = ("id", "source", "target", "sha256")
        missing = [key for key in required if not value.get(key)]
        if missing:
            raise ValueError(f"patch is missing required fields: {', '.join(missing)}")
        replacements = value.get("replacements")
        if replacements is None and value.get("old") is not None:
            replacements = [{
                "old": value.get("old"),
                "new": value.get("new", ""),
                "old_count": value.get("old_count"),
            }]
        return cls(
            id=str(value["id"]),
            source=str(value["source"]),
            description=str(value.get("description", "")),
            target=Path(str(value["target"])),
            sha256=str(value["sha256"]).lower(),
            diff=(manifest_dir / str(value.get("diff", ""))).resolve(),
            enabled=bool(value.get("enabled", True)),
            compatible=dict(value.get("compatible", {})),
            kind=str(value.get("kind", "diff")),
            old=value.get("old"),
            new=value.get("new"),
            output=value.get("output"),
            arguments=[str(argument) for argument in value.get("arguments", [])],
            post_sha256=str(value["post_sha256"]).lower() if value.get("post_sha256") else None,
            old_count=int(value["old_count"]) if value.get("old_count") is not None else None,
            replacements=[dict(item) for item in replacements] if replacements is not None else [],
            inner=value.get("inner"),
            env={str(key): str(val) for key, val in (value.get("env") or {}).items()},
            sha256_alt=[str(h).lower() for h in value.get("sha256_alt", [])],
            post_sha256_alt=[str(h).lower() for h in value.get("post_sha256_alt", [])],
            start_options=[str(o) for o in value.get("start_options", [])],
            signature=str(value["signature"]) if value.get("signature") else None,
            file=(manifest_dir / str(value["file"])).resolve() if value.get("file") else None,
            bytes=int(value["bytes"]) if value.get("bytes") is not None else None,
            upsert=bool(value.get("upsert", False)),
        )
