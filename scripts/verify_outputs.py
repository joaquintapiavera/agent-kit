"""Read-only aggregate evidence. Never execute document code or fetch links."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree as ET

from inspect_pptx import inspect, part, summary


class Anchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = set()
        self.links = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if fields.get("id"):
            self.targets.add(fields["id"])
        if tag == "a" and fields.get("name"):
            self.targets.add(fields["name"])
        href = fields.get("href") or ""
        if tag in ("a", "area") and href.startswith("#") and len(href) > 1:
            self.links.append(unquote(href[1:]))


def check(path):
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm"):
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError()
        parser = Anchors()
        parser.feed(path.read_text(encoding="utf-8-sig"))
        parser.close()
        return dict(fragments=len(parser.links),
                    missingFragments=sum(link not in parser.targets for link in parser.links))
    if suffix == ".pptx":
        deck = summary(inspect(path))
        return dict(slides=deck["slideCount"], **{
            key: sum(slide[key] for slide in deck["slides"])
            for key in ("outsideSlide", "pictureOnly")})
    if suffix not in (".docx", ".xlsx"):
        raise ValueError()
    with ZipFile(path) as archive:
        if suffix == ".docx":
            body = part(archive, "word/document.xml").find("{*}body")
            if body is None:
                raise ValueError()
            words = sum(len("".join(n.text or "" for n in p.iterfind(".//{*}t")).split())
                        for p in body.iterfind(".//{*}p"))
            return dict(bodyWordsIncludingTables=words, tables=len(body.findall(".//{*}tbl")))
        part(archive, "xl/workbook.xml")
        sheets = [n for n in archive.namelist() if re.fullmatch(r"xl/worksheets/[^/]+\.xml", n)]
        if not sheets or sum(archive.getinfo(n).file_size for n in sheets) > 64 * 1024 * 1024:
            raise ValueError()
        formulas = missing = errors = 0
        for name in sheets:
            sheet = part(archive, name)
            for cell in sheet.iterfind(".//{*}c"):
                errors += cell.get("t") == "e"
                if cell.find("{*}f") is not None:
                    formulas += 1
                    missing += not cell.findtext("{*}v")
        return dict(worksheets=len(sheets), formulas=formulas, cachedErrors=errors,
                    emptyFormulaCaches=missing)


def main(arguments):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    results = []
    failed = False
    for index, path in enumerate(parser.parse_args(arguments).files, 1):
        try:
            counts = check(path)
            failed |= bool(counts.get("missingFragments") or counts.get("cachedErrors"))
        except (OSError, ValueError, RuntimeError, BadZipFile, KeyError, ET.ParseError, TypeError):
            counts = {"error": "Cannot inspect file or unsupported format"}
            failed = True
        results.append({"index": index, **counts})
    print(json.dumps(results, separators=(",", ":")))
    return int(failed)
