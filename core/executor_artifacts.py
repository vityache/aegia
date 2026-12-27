"""Materialize a file-only executor response inside a fresh result directory."""

import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from textwrap import wrap
from xml.etree import ElementTree as ET
from zipfile import ZipFile

NAME = re.compile(r"[\w][\w .-]{0,79}", re.UNICODE)
TEXT = {".md", ".txt", ".json", ".csv", ".html", ".css", ".js", ".py", ".svg"}
FORMATS = TEXT | {".pptx"}
BLOCKED = re.compile(
    r"(?i)(?:https?://|file://|\.\./|/(?:home|etc|proc|root|tmp)/|[A-Z]:\\|"
    r"-----BEGIN |\b(?:sk[-_]|ghp_|github_pat_|xox[baprs]-)[\w-]{12,}|\b\d{7,}:[\w-]{16,})"
)
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "files"],
    "properties": {
        "summary": {"type": "string"},
        "files": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "content"],
            "properties": {"name": {"type": "string"}, "content": {"type": "string"}},
        }},
    },
}
GUIDANCE = """Create the deliverables requested by the user. Return a short summary and the complete files.
Each file must have a simple filename, no directory, and use an allowed extension:
.md, .txt, .json, .csv, .html, .css, .js, .py, .svg, .pptx.
For .pptx, return slide text: a line beginning with '# ' starts each slide, followed by its editable text.
Use UTF-8, local relative references, and no credentials, personal information or external links.
Return a working self-contained prototype when asked. No tools or existing project files are available.
If you cannot fulfill the request, explain it in the summary and return no files."""

ODF = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
}


def _element(parent, tag, **attrs):
    def qualified(name):
        prefix, local = name.split("_", 1)
        return f"{{{ODF[prefix]}}}{local.replace('_', '-')}"

    return ET.SubElement(parent, qualified(tag), {qualified(key): value for key, value in attrs.items()})


def _slides(path, content, staging, converter):
    slides = ["# " + part.strip() for part in re.split(r"(?m)^# ", content) if part.strip()]
    if not content.lstrip().startswith("# ") or not 1 <= len(slides) <= 16 or not converter:
        raise ValueError("presentation format unavailable")
    for prefix, namespace in ODF.items():
        ET.register_namespace(prefix, namespace)
    root = ET.Element(f"{{{ODF['office']}}}document", {
        f"{{{ODF['office']}}}version": "1.3",
        f"{{{ODF['office']}}}mimetype": "application/vnd.oasis.opendocument.presentation",
    })
    styles = _element(root, "office_automatic_styles")
    layout = _element(styles, "style_page_layout", style_name="wide")
    _element(layout, "style_page_layout_properties", fo_page_width="33.87cm", fo_page_height="19.05cm",
             style_print_orientation="landscape")
    graphics = _element(styles, "style_style", style_name="TextFrame", style_family="graphic")
    _element(graphics, "style_graphic_properties", draw_fill="none", draw_stroke="none",
             draw_auto_grow_width="false", draw_auto_grow_height="false")
    for name, font in (("Title", "28pt"), ("Body", "17pt"), ("Compact", "14pt")):
        style = _element(styles, "style_style", style_name=name, style_family="paragraph")
        _element(style, "style_text_properties", fo_font_size=font, fo_color="#18344C")
    masters = _element(root, "office_master_styles")
    _element(masters, "style_master_page", style_name="Master", style_page_layout_name="wide")
    presentation = _element(_element(root, "office_body"), "office_presentation")
    for index, slide in enumerate(slides, 1):
        heading, _, body = slide[2:].partition("\n")
        paragraphs = [line.strip() for line in body.splitlines() if line.strip()]
        if not heading or len(heading) > 120 or len(paragraphs) > 10 or any(len(row) > 150 for row in paragraphs):
            raise ValueError("slide exceeds text limit")
        lines = [line for paragraph in paragraphs for line in wrap(paragraph, width=65)]
        body_style = "Body"
        if len(lines) > 13:
            lines = [line for paragraph in paragraphs for line in wrap(paragraph, width=78)]
            body_style = "Compact"
        if len(lines) > 17:
            raise ValueError("slide does not fit")
        page = _element(presentation, "draw_page", draw_name=f"Slide {index}", draw_master_page_name="Master")
        frame = _element(page, "draw_frame", draw_style_name="TextFrame",
                         svg_x="1.9cm", svg_y="1.5cm", svg_width="24cm", svg_height="13cm")
        box = _element(frame, "draw_text_box")
        for line in wrap(heading, width=41):
            _element(box, "text_p", text_style_name="Title").text = line
        _element(box, "text_p")
        for line in lines:
            _element(box, "text_p", text_style_name=body_style).text = line
    source = staging / path.with_suffix(".fodp").name
    ET.ElementTree(root).write(source, encoding="utf-8", xml_declaration=True)
    subprocess.run([converter, f"-env:UserInstallation={(staging / 'office').as_uri()}", "--headless",
                    "--infilter=OpenDocument Presentation Flat XML",
                    "--convert-to", "pptx:Impress MS PowerPoint 2007 XML", "--outdir", str(path.parent), str(source)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=30)
    with ZipFile(path) as deck:
        if deck.testzip() or "ppt/presentation.xml" not in deck.namelist():
            raise ValueError("invalid presentation")


def materialize(raw, output, staging, converter):
    if len(raw) > 600_000:
        raise ValueError("result too large")
    data = json.loads(raw)
    summary, files = data["summary"], data["files"]
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 1800 or BLOCKED.search(summary):
        raise ValueError("invalid result summary")
    if not isinstance(files, list) or not 1 <= len(files) <= 12:
        raise ValueError("no deliverable files")
    validated = {}
    names = set()
    for item in files:
        name, content = item["name"], item["content"]
        if (not isinstance(name, str) or not NAME.fullmatch(name) or name != name.rstrip(" .")
                or Path(name).suffix.lower() not in FORMATS or name.casefold() in names
                or not isinstance(content, str) or not content.strip() or BLOCKED.search(content)
                or any(not c.isprintable() and c not in "\r\n\t" for c in content)):
            raise ValueError("invalid deliverable file")
        names.add(name.casefold())
        validated[name] = content
    with TemporaryDirectory(prefix=".draft-", dir=output.parent) as temp:
        draft = Path(temp) / "files"
        draft.mkdir(mode=0o700)
        for name, content in validated.items():
            path = draft / name
            if path.suffix.lower() == ".pptx":
                _slides(path, content, staging, converter)
            else:
                with path.open("x", encoding="utf-8") as file:
                    file.write(content)
        draft.rename(output)
    return summary, list(validated)
