#!/usr/bin/env python3
"""Unofficial Codex Desktop zh-CN + fast-start patcher.

This tool patches a *local copy* of the Codex Desktop app directory:

1. i18n: flip the built-in `enable_i18n` fallback from false to true so
   the React UI uses the bundled zh-CN translations.
2. Fast start: shorten the Statsig initialize deadline from 30s to a few
   seconds. When ab.chatgpt.com is unreachable the renderer otherwise
   blocks startup for ~30s before mounting the chat routes.

It does NOT contain or download any OpenAI binaries. It only rewrites
bytes in files the user already has, then rebuilds ASAR integrity hashes
and the ElectronAsarIntegrity metadata in ChatGPT.exe.

Usage:
  python codex_zh_patcher.py --app-dir "C:\\path\\to\\app" --dry-run
  python codex_zh_patcher.py --app-dir "C:\\path\\to\\app" --apply
  python codex_zh_patcher.py --app-dir "C:\\path\\to\\app" --restore
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
from pathlib import Path

I18N_OLD = b'enable_i18n",!1'
I18N_NEW = b'enable_i18n",!0'
STATSIG_PREFIX = b"null==this._netConfig.networkTimeoutMs)return Date.now()+"
DEFAULT_TIMEOUT_SECONDS = 2
BLOCK_SIZE_DEFAULT = 4194304


class PatchError(RuntimeError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def walk_entries(node, path=""):
    for name, entry in node.get("files", {}).items():
        full = path + "/" + name
        if "files" in entry:
            yield from walk_entries(entry, full)
        else:
            yield full, entry


class Asar:
    def __init__(self, path: Path):
        self.path = path
        self.original = path.read_bytes()
        self.data = bytearray(self.original)
        size1, header_size = struct.unpack("<II", self.data[0:8])
        size2, string_size = struct.unpack("<II", self.data[8:16])
        self.header_size = header_size
        self.string_size = string_size
        self.base = 8 + header_size
        self.header_bytes = bytes(self.data[16:16 + string_size])
        self.header = json.loads(self.header_bytes)
        self.modified_paths: set[str] = set()
        self._check_header_roundtrip()

    def _check_header_roundtrip(self) -> None:
        """Refuse to patch if re-serializing would change the header bytes."""
        dumped = self._dump_header()
        if dumped != self.header_bytes:
            raise PatchError(
                f"{self.path.name}: ASAR header does not round-trip with this "
                "Python version; refusing to modify it. Please open an issue "
                "with your Codex version."
            )

    def _dump_header(self) -> bytes:
        return json.dumps(
            self.header, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

    def entries(self):
        yield from walk_entries(self.header)

    def entry_span(self, entry) -> tuple[int, int]:
        start = self.base + int(entry["offset"])
        return start, start + int(entry["size"])

    def locate(self, pattern: bytes, only_js: bool = False):
        hits = []
        for path, entry in self.entries():
            if "offset" not in entry or "integrity" not in entry:
                continue
            if only_js and not path.endswith(".js"):
                continue
            start, end = self.entry_span(entry)
            segment = bytes(self.data[start:end])
            count = segment.count(pattern)
            if count:
                hits.append((path, entry, start, segment.find(pattern), count))
        return hits

    def apply(self, path: str, entry, start: int, index: int, old: bytes, new: bytes) -> None:
        if len(old) != len(new):
            raise PatchError("internal error: replacement must keep byte length")
        pos = start + index
        if bytes(self.data[pos:pos + len(old)]) != old:
            raise PatchError(f"{path}: unexpected bytes at offset {index}")
        self.data[pos:pos + len(new)] = new
        self.modified_paths.add(path)

    def rebuild(self) -> str:
        """Recompute integrity for modified entries and return header hash."""
        by_path = {path: entry for path, entry in self.entries()}
        for path in sorted(self.modified_paths):
            entry = by_path[path]
            start, end = self.entry_span(entry)
            body = bytes(self.data[start:end])
            old_integrity = entry.get("integrity", {})
            block_size = int(old_integrity.get("blockSize", BLOCK_SIZE_DEFAULT))
            entry["integrity"] = {
                "algorithm": old_integrity.get("algorithm", "SHA256"),
                "blockSize": block_size,
                "hash": sha256(body),
                "blocks": [
                    sha256(body[i:i + block_size])
                    for i in range(0, len(body), block_size)
                ],
            }
        new_header = self._dump_header()
        if len(new_header) != self.string_size:
            raise PatchError(
                f"{self.path.name}: header length changed "
                f"({self.string_size} -> {len(new_header)}); aborting"
            )
        self.data[16:16 + self.string_size] = new_header
        return sha256(new_header)

    def save(self, backup: bool = True) -> None:
        if backup:
            backup_path = self.path.with_name(self.path.name + ".orig")
            if not backup_path.exists():
                backup_path.write_bytes(self.original)
        self.path.write_bytes(self.data)

    def verify(self) -> None:
        """Recompute every entry hash and compare with the header."""
        checked = 0
        for path, entry in self.entries():
            if "offset" not in entry or "integrity" not in entry:
                continue
            start, end = self.entry_span(entry)
            body = bytes(self.data[start:end])
            integrity = entry["integrity"]
            block_size = int(integrity.get("blockSize", BLOCK_SIZE_DEFAULT))
            actual = sha256(body)
            blocks = [
                sha256(body[i:i + block_size])
                for i in range(0, len(body), block_size)
            ]
            recorded_blocks = integrity.get("blocks", [])
            blocks_ok = blocks == recorded_blocks or (
                len(body) == 0 and recorded_blocks == [sha256(b"")]
            )
            if actual != integrity.get("hash") or not blocks_ok:
                raise PatchError(f"{self.path.name}: integrity mismatch for {path}")
            checked += 1
        print(f"  integrity OK: {checked} entries checked")


def find_exe_metadata(blob: bytes) -> tuple[int, int, list]:
    marker = b'[{"file":"resources'
    start = blob.find(marker)
    if start < 0:
        raise PatchError(
            "ChatGPT.exe: ElectronAsarIntegrity metadata not found. "
            "This build may not enforce ASAR integrity; use --no-exe only "
            "if you know what you are doing."
        )
    end = blob.find(b"]", start)
    if end < 0:
        raise PatchError("ChatGPT.exe: malformed integrity metadata")
    end += 1
    try:
        items = json.loads(blob[start:end].decode("latin1"))
    except Exception as exc:  # pragma: no cover - defensive
        raise PatchError(f"ChatGPT.exe: cannot parse integrity metadata: {exc}")
    return start, end, items


def metadata_key(item: dict) -> str:
    file_name = item.get("file", "").replace("/", "\\")
    if file_name.endswith("webview.asar"):
        return "webview.asar"
    if file_name.endswith("app.asar"):
        return "app.asar"
    return file_name


def patch_one_asar(asar: Asar, name: str, do_i18n: bool, timeout_seconds: int) -> dict:
    """Patch i18n and/or Statsig in one ASAR. Returns new header hashes."""
    changed = False

    if do_i18n:
        already = asar.locate(I18N_NEW, only_js=True)
        pending = asar.locate(I18N_OLD, only_js=True)
        if pending:
            if len(pending) != 1 or pending[0][4] != 1:
                raise PatchError(
                    f"{name}: found i18n pattern in {len(pending)} files, "
                    "expected exactly one. This Codex version may have changed."
                )
            path, entry, start, index, _ = pending[0]
            asar.apply(path, entry, start, index, I18N_OLD, I18N_NEW)
            print(f"  i18n: patched {path}")
            changed = True
        elif already:
            print("  i18n: already patched")
        else:
            print("  i18n: pattern not found (skipped)")

    if timeout_seconds:
        old = STATSIG_PREFIX + b"3e4"
        new = STATSIG_PREFIX + f"{timeout_seconds}e3".encode()
        already = asar.locate(new)
        pending = asar.locate(old)
        if pending:
            if len(pending) != 1 or pending[0][4] != 1:
                raise PatchError(
                    f"{name}: found Statsig deadline in {len(pending)} places, "
                    "expected exactly one. This Codex version may have changed."
                )
            path, entry, start, index, _ = pending[0]
            asar.apply(path, entry, start, index, old, new)
            print(f"  statsig: {path} (30s -> {timeout_seconds}s)")
            changed = True
        elif already:
            print("  statsig: already patched")
        else:
            print("  statsig: pattern not found (skipped)")

    if not changed:
        # Nothing to do for this ASAR; report the current header hash.
        return {"changed": False, "header_hash": sha256(asar.header_bytes)}

    header_hash = asar.rebuild()
    return {"changed": True, "header_hash": header_hash}


def patch_app(app_dir: Path, timeout_seconds: int, do_i18n: bool, do_statsig: bool,
              dry_run: bool) -> int:
    resources = app_dir / "resources"
    exe_path = app_dir / "ChatGPT.exe"
    asar_paths = {
        "webview.asar": resources / "webview.asar",
        "app.asar": resources / "app.asar",
    }

    if not exe_path.is_file():
        raise PatchError(f"ChatGPT.exe not found in {app_dir}")
    for name, path in asar_paths.items():
        if not path.is_file():
            raise PatchError(f"{name} not found in {resources}")

    print(f"App dir: {app_dir}")
    print("Loading ASAR headers...")
    asars = {name: Asar(path) for name, path in asar_paths.items()}

    results = {}
    for name, asar in asars.items():
        print(f"[{name}]")
        results[name] = patch_one_asar(
            asar, name, do_i18n=do_i18n,
            timeout_seconds=timeout_seconds if do_statsig else 0,
        )

    if dry_run:
        print("\nDry run: no files were written.")
        for name, result in results.items():
            print(f"  {name}: changed={result['changed']} header={result['header_hash']}")
        return 0

    changed = {name: result for name, result in results.items() if result["changed"]}
    if not changed:
        print("\nNothing to do (already patched).")
        return 0

    # Update the exe metadata *before* writing the ASARs, so a failure here
    # cannot leave the app in a state where the ASARs are new but the exe
    # still expects the old hashes.
    exe_original = exe_path.read_bytes()
    exe_data = bytearray(exe_original)
    meta_start, meta_end, items = find_exe_metadata(exe_original)
    meta_by_key = {metadata_key(item): item for item in items}
    exe_changed = False
    for name, result in changed.items():
        item = meta_by_key.get(name)
        if item is None:
            raise PatchError(f"ChatGPT.exe: no integrity entry for {name}")
        old_hash = item.get("value", "")
        new_hash = result["header_hash"]
        if old_hash == new_hash:
            continue
        if len(old_hash) != 64 or len(new_hash) != 64:
            raise PatchError("unexpected hash length in exe metadata")
        old_bytes = old_hash.encode()
        if exe_original.count(old_bytes) != 1:
            raise PatchError(
                f"ChatGPT.exe: old hash for {name} is not unique; aborting"
            )
        pos = exe_original.find(old_bytes)
        exe_data[pos:pos + 64] = new_hash.encode()
        print(f"ChatGPT.exe: {name} {old_hash[:12]}... -> {new_hash[:12]}...")
        exe_changed = True

    if exe_changed:
        exe_backup = exe_path.with_name(exe_path.name + ".orig")
        if not exe_backup.exists():
            exe_backup.write_bytes(exe_original)
        exe_path.write_bytes(exe_data)

    for name, result in changed.items():
        print(f"Writing {name}...")
        asars[name].save(backup=True)

    print("\nVerifying...")
    for name, result in changed.items():
        asar = Asar(asar_paths[name])
        asar.verify()
        recorded = sha256(asar.header_bytes)
        if recorded != result["header_hash"]:
            raise PatchError(f"{name}: header hash changed unexpectedly")
        meta = {metadata_key(i): i for i in find_exe_metadata(exe_path.read_bytes())[2]}
        if meta[name]["value"] != recorded:
            raise PatchError(f"ChatGPT.exe: metadata mismatch for {name}")
        print(f"  {name}: header {recorded[:16]}... matches exe")

    print("\nDone. Launch ChatGPT.exe from the app folder.")
    print("If Windows shows a security prompt, allow the app to run.")
    return 0


def restore_app(app_dir: Path) -> int:
    resources = app_dir / "resources"
    targets = [
        resources / "webview.asar",
        resources / "app.asar",
        app_dir / "ChatGPT.exe",
    ]
    restored = 0
    for target in targets:
        backup = target.with_name(target.name + ".orig")
        if backup.exists():
            target.write_bytes(backup.read_bytes())
            print(f"restored {target}")
            restored += 1
        else:
            print(f"skip {target} (no .orig backup)")
    if not restored:
        raise PatchError("no .orig backups found; nothing to restore")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Unofficial Codex Desktop zh-CN + fast-start patcher",
    )
    parser.add_argument(
        "--app-dir", required=True,
        help='Path to the Codex "app" folder (contains ChatGPT.exe and resources)',
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true", help="Show what would be patched")
    group.add_argument("--apply", action="store_true", help="Apply patches (creates .orig backups)")
    group.add_argument("--restore", action="store_true", help="Restore from .orig backups")
    parser.add_argument(
        "--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS,
        help="Statsig initialize deadline in seconds (1-9, default 2)",
    )
    parser.add_argument("--skip-i18n", action="store_true", help="Do not patch i18n")
    parser.add_argument("--skip-statsig", action="store_true", help="Do not patch Statsig")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    app_dir = Path(os.path.expandvars(os.path.expanduser(args.app_dir))).resolve()
    try:
        if args.restore:
            return restore_app(app_dir)
        if not 1 <= args.timeout_seconds <= 9:
            raise PatchError("--timeout-seconds must be between 1 and 9")
        return patch_app(
            app_dir,
            timeout_seconds=args.timeout_seconds,
            do_i18n=not args.skip_i18n,
            do_statsig=not args.skip_statsig,
            dry_run=args.dry_run,
        )
    except (PatchError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
