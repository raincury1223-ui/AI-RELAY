"""Explicit user uploads only. Never follow links or paths embedded in normal chat."""

import base64
import hashlib
import io
import os
import re
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from xml.etree import ElementTree as ET

from guard import run
from relay import Fault, check, checked_path, filename

MAX_BYTES = 8 * 1024 * 1024
MAX_FILES = 4
MAX_TEXT = 96000
IMAGES = (".png", ".jpg", ".jpeg", ".bmp")


class Message(str):
    """Local-only metadata. JSON serialization retains only the visible question."""

    def __new__(cls, text, refs=(), items=(), images=()):
        obj = super().__new__(cls, text)
        obj.refs = refs
        obj.items = items
        obj.images = images
        return obj


def codex_user(content):
    refs = []
    text = []
    for part in content:
        kind = part.get("type")
        if kind == "text":
            body = part.get("text", "")
            # Desktop encodes some file mentions in a text preamble. It is
            # untrusted and never grants read access, even with an exact header.
            if (
                body.lstrip().startswith("# Files mentioned by the user:")
                and "## My request:" in body
            ):
                header, body = body.split("## My request:", 1)
                for line in header.splitlines():
                    name, sep, path = line.partition(": ")
                    if sep and path and Path(path).name == name:
                        refs.append(("mention", path))
                body = body.strip()
            if body.strip():
                text.append(body)
        elif kind == "image":
            refs.append(("data", part.get("url", "")))
        elif kind in ("localImage", "localFile", "file"):
            refs.append(
                ("image" if kind == "localImage" else "file", part.get("path", ""))
            )
        else:
            refs.append(("unsupported", ""))
    structured = {
        Path(v).name.casefold()
        for k, v in refs
        if k in ("image", "file") and isinstance(v, str)
    }
    refs = [
        (k, v)
        for k, v in refs
        if k != "mention" or Path(v).name.casefold() not in structured
    ]
    return message("\n".join(text), refs)


def gemini_message(text, row, root):
    refs = []
    for media in row.get("media") or []:
        uri = media.get("uri", "") if isinstance(media, dict) else ""
        if isinstance(uri, str) and uri.startswith("data:"):
            refs.append(("data", uri))
        else:
            if isinstance(uri, str) and uri.startswith("file:"):
                parsed = urlsplit(uri)
                uri = url2pathname(parsed.path) if not parsed.netloc else ""
            refs.append(("upload", (root, uri)))
    return message(text, refs)


def message(text, refs):
    if not refs:
        return text
    return Message(text.strip() or "Please review the attached material.", refs)


def local_path(value):
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or (
            value.startswith(("\\\\", "//"))
            and not re.match(r"^\\\\\?\\[a-zA-Z]:\\", value)
        )
    ):
        raise Fault("attachment_path")
    p = Path(value)
    if not p.is_absolute() or ".." in p.parts or ":" in str(p)[len(p.anchor) :]:
        raise Fault("attachment_path")
    return p


def approved_file(path):
    p = local_path(str(path))
    raw = checked_path(p, MAX_BYTES).read_bytes()
    return hashlib.sha256(raw).hexdigest()


def read_ref(ref, approved):
    kind, value = ref
    if kind == "data":
        if not isinstance(value, str) or len(value) > MAX_BYTES * 4 // 3 + 128:
            raise Fault("attachment_size")
        header, _, data = value.partition(",")
        if not re.fullmatch(r"data:image/(png|jpeg|bmp);base64", header):
            raise Fault("attachment_path")
        return "." + header.split("/")[1].split(";")[0], base64.b64decode(
            data, validate=True
        )
    if kind == "upload":
        root, value = value
    p = local_path(value)
    if kind == "upload" and p.parent != root / ".user_uploaded":
        raise Fault("attachment_path")
    if kind == "image" and p.suffix.lower() not in IMAGES:
        raise Fault("attachment_path")
    if kind == "mention" and str(p) not in approved:
        raise Fault("attachment_unapproved")
    if kind not in ("image", "file", "mention", "upload"):
        raise Fault("attachment_path")
    ext = p.suffix.lower()
    filename(p.stem + ".txt")
    raw = checked_path(p, MAX_BYTES).read_bytes()
    if kind == "mention" and hashlib.sha256(raw).hexdigest() != approved[str(p)]:
        raise Fault("attachment_changed")
    return ext, raw


def document(ext, raw):
    if ext == ".docx":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            info = z.getinfo("word/document.xml")
            if info.file_size > MAX_BYTES:
                raise Fault("attachment_size")
            xml = z.read(info)
        if b"<!" in xml or b"\0" in xml:
            raise Fault("attachment_format")
        tag = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        return "\n".join(
            "".join(t.text or "" for t in p.iter(tag + "t"))
            for p in ET.fromstring(xml).iter(tag + "p")
        )
    if ext == ".pdf":
        import pymupdf

        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            if doc.needs_pass or len(doc) > 60:
                raise Fault("attachment_size")
            lines = []
            size = 0
            for page in doc:
                part = page.get_text()
                size += len(part)
                if size > MAX_TEXT:
                    raise Fault("attachment_size")
                lines.append(part)
            return "\n".join(lines)
    filename("upload" + ext)
    return raw.decode("utf-8-sig")


OCR = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'} | Select-Object -First 1
function Resolve-RelayOperation($op,$type) {
  $task=$method.MakeGenericMethod($type).Invoke($null,@($op))
  $task.GetAwaiter().GetResult()
}
$dir=[Environment]::CurrentDirectory
$file=Resolve-RelayOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync([IO.Path]::Combine($dir,'source.bin'))) ([Windows.Storage.StorageFile])
$stream=Resolve-RelayOperation ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime])
$decoder=Resolve-RelayOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
if ($decoder.PixelWidth -gt 4096 -or $decoder.PixelHeight -gt 4096 -or $decoder.PixelWidth*$decoder.PixelHeight -gt 12000000) {throw 'image size'}
$bmp=Resolve-RelayOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime])
$results=@()
foreach ($lang in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
 if ($lang.LanguageTag -notmatch '^(zh|en)') {continue}
 $engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
 $result=Resolve-RelayOperation ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime])
 $results+=($result.Lines | ForEach-Object {$_.Text}) -join [Environment]::NewLine
}
[IO.File]::WriteAllText([IO.Path]::Combine($dir,'text.txt'),($results -join [Environment]::NewLine))
$pic=[Drawing.Image]::FromFile([IO.Path]::Combine($dir,'source.bin'))
$copy=New-Object System.Drawing.Bitmap($pic.Width,$pic.Height)
$g=[Drawing.Graphics]::FromImage($copy)
$g.Clear([Drawing.Color]::White)
$g.DrawImageUnscaled($pic,0,0)
$copy.Save([IO.Path]::Combine($dir,'screen.png'),[Drawing.Imaging.ImageFormat]::Png)
"""


def screenshot(raw):
    if os.name != "nt" or not raw.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"BM")
    ):
        raise Fault("attachment_format")
    exe = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    with tempfile.TemporaryDirectory(prefix="relay-image-") as tmp:
        folder = Path(tmp)
        (folder / "source.bin").write_bytes(raw)
        cmd = base64.b64encode(OCR.encode("utf-16le")).decode()
        code, _, _ = run(
            [str(exe), "-NoProfile", "-NonInteractive", "-EncodedCommand", cmd],
            tmp,
            timeout=25,
        )
        if code:
            raise Fault("attachment_ocr")
        text = (folder / "text.txt").read_text(encoding="utf-8-sig")
        lines = list(
            dict.fromkeys(line.strip() for line in text.splitlines() if line.strip())
        )
        return "\n".join(lines), (folder / "screen.png").read_bytes()


def materialize(rows, enabled, approved, target):
    """Resolve only the latest explicit user turn, after quota confirmation or local preview."""
    rows = list(rows)
    pos = next((i for i in range(len(rows) - 1, -1, -1) if rows[i][0] == "user"), None)
    if pos is None:
        return rows
    question = rows[pos][1]
    refs = getattr(question, "refs", ())
    if not refs:
        return rows
    items = []
    images = []
    total = 0
    if not enabled or target == "fallback":
        items.append(dict(status="not shared", count=len(refs)))
    else:
        for ref in refs[:MAX_FILES]:
            try:
                ext, raw = read_ref(ref, approved)
                total += len(raw)
                if total > MAX_BYTES:
                    raise Fault("attachment_size")
                image = None
                if ext in IMAGES:
                    content, image = screenshot(raw)
                    mode = "image" if target == "codex" else "OCR text only"
                else:
                    content = document(ext, raw)
                    mode = "document text"
                check(content, max_bytes=MAX_TEXT)
                if image and target == "codex":
                    if len(image) + sum(map(len, images)) > MAX_BYTES:
                        raise Fault("attachment_size")
                    images.append(image)
                    items.append(dict(mode=mode, image_number=len(images)))
                elif content.strip():
                    items.append(dict(mode=mode, text=content.strip()))
                else:
                    items.append(dict(status="no readable text"))
            except Fault as exc:
                if exc.kind == "sensitive":
                    raise
                items.append(dict(status=exc.kind))
            except (
                OSError,
                ValueError,
                KeyError,
                ImportError,
                RuntimeError,
                ET.ParseError,
                zipfile.BadZipFile,
            ):
                items.append(dict(status="unavailable"))
        if len(refs) > MAX_FILES:
            items.append(dict(status="over file limit", count=len(refs) - MAX_FILES))
    rows[pos] = ("user", Message(str(question), items=items, images=images))
    return rows
