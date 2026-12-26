"""Reset a project's subtitle state for testing.

Usage: python reset-subtitles.py <project_dir>

Why a Python script instead of inline PowerShell:
PowerShell's `Set-Content -Encoding UTF8` writes a BOM, and Rust's serde_json
rejects a BOM, which made the project file unreadable during stage 2 testing.
This script always writes UTF-8 without BOM.
"""

import json
import pathlib
import sys


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: reset-subtitles.py <project_dir>")
        return 2

    project_dir = pathlib.Path(sys.argv[1])
    target = project_dir / "project.json"
    if not target.is_file():
        print(f"project.json not found: {target}")
        return 1

    raw = target.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
        print("removed BOM")

    data = json.loads(raw.decode("utf-8"))
    data["subtitles"] = None
    ai_state = data.setdefault("aiState", {})
    task = ai_state.setdefault("subtitleTask", {})
    task["status"] = "idle"
    task["model"] = None

    subtitles_dir = project_dir / "subtitles"
    for name in ("subtitles.srt", "subtitles.vtt", "subtitles.json"):
        path = subtitles_dir / name
        if path.is_file():
            path.unlink()
            print(f"removed {name}")

    target.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
    print("project.json subtitle state reset")
    return 0


if __name__ == "__main__":
    sys.exit(main())
