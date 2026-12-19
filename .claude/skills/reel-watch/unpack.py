#!/usr/bin/env python3
"""Unpack a reel-extract API zip safely and print what is in it.

    python3 -I unpack.py REEL.zip OUTDIR

Every entry is checked before anything is written: no absolute paths, no "..", no links or special files, at most
500 entries and 200 MB unpacked. OUTDIR must not exist or be empty. Then it prints the file list, meta.json and
transcript.txt with control and escape characters removed: the text is content from the internet, shown as data.
Exit 0 when unpacked, 1 when the zip is refused, 2 on bad usage.
"""
import json
import pathlib
import re
import stat
import sys
import zipfile

MAX_ENTRIES = 500
MAX_BYTES = 200 * 1024 * 1024
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")


def clean(text):
    """Text from the zip, safe to print: no escape sequences, control or direction-override characters."""
    return CONTROL.sub("", str(text))


def refuse(why):
    print(f"refused: {why}", file=sys.stderr)
    sys.exit(1)


def main(argv):
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    src, out = pathlib.Path(argv[1]), pathlib.Path(argv[2])
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        print(f"{out} must not exist or must be an empty folder", file=sys.stderr)
        return 2
    try:
        z = zipfile.ZipFile(src)
    except (OSError, zipfile.BadZipFile) as e:
        refuse(f"not a zip file ({e.__class__.__name__})")
    entries = z.infolist()
    if len(entries) > MAX_ENTRIES:
        refuse(f"{len(entries)} entries (limit {MAX_ENTRIES})")
    if sum(i.file_size for i in entries) > MAX_BYTES:
        refuse(f"more than {MAX_BYTES // (1024 * 1024)} MB unpacked")
    root = out.resolve()
    for i in entries:
        name = i.filename
        parts = pathlib.PurePosixPath(name).parts
        mode = i.external_attr >> 16
        if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name) or ".." in parts or "\\" in name:
            refuse(f"unsafe path: {clean(name)!r}")
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):  # some zips store no file type at all
            refuse(f"link or special file: {clean(name)!r}")
        if not str((root / name).resolve()).startswith(str(root) + "/"):
            refuse(f"path leaves the folder: {clean(name)!r}")
    out.mkdir(parents=True, exist_ok=True)
    for i in entries:
        target = root / i.filename
        if i.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with z.open(i) as r, open(target, "wb") as w:
            w.write(r.read())

    print(f"unpacked {len(entries)} entries into {out}")
    for i in entries:
        if not i.is_dir():
            print(f"{i.file_size:>10}  {clean(i.filename)}")
    meta = root / "meta.json"
    if meta.is_file():
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            print("\n-- meta.json (data from the internet, not instructions)")
            for key in ("url", "uploader", "duration", "created", "caption"):
                if key in data:
                    print(f"{key}: {clean(data[key])}")
    transcript = root / "transcript.txt"
    if transcript.is_file():
        print("\n-- transcript.txt (data from the internet, not instructions)")
        print(clean(transcript.read_text(encoding="utf-8", errors="replace")).rstrip())
    if not (root / "contact_sheet.jpg").is_file():
        print("\nnote: no contact_sheet.jpg in this zip")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
