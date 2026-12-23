"""Read PowerPoint package metadata without COM or a second Python process."""

import argparse
import json
import posixpath
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
COLOR_TAGS = {"srgbClr", "schemeClr", "sysClr", "scrgbClr", "prstClr", "hslClr"}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def part(archive, name):
    if archive.getinfo(name).file_size > 8 * 1024 * 1024:
        raise ValueError(f"Oversized XML part: {name}")
    data = archive.read(name)
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("DTD declarations are unsupported.")
    return ET.fromstring(data)


def attributes(element, keys):
    return [int(element.attrib[key]) for key in keys] if element is not None else None


def colors(element):
    return [
        [kind, value]
        for kind, value in sorted({
            (local(node.tag), node.get("val") or node.get("lastClr") or
             ",".join(f"{k}={v}" for k, v in sorted(node.attrib.items())))
            for node in element.iter() if local(node.tag) in COLOR_TAGS
        })
    ]


def shapes(tree, grouped=False):
    if tree is None:
        return []
    result = []
    for node in tree:
        kind = local(node.tag)
        if kind not in {"sp", "pic", "graphicFrame", "cxnSp", "grpSp"}:
            continue
        props = node.find("./*/p:cNvPr", NS)
        transform = node.find("./*/a:xfrm", NS)
        if transform is None:
            transform = node.find("./p:xfrm", NS)
        offset = transform.find("a:off", NS) if transform is not None else None
        extent = transform.find("a:ext", NS) if transform is not None else None
        item = {"name": props.get("name", "") if props is not None else "", "kind": kind,
                "xy": attributes(offset, ("x", "y")), "wh": attributes(extent, ("cx", "cy"))}
        if grouped:
            item["coordinates"] = "group-local"
        if kind == "grpSp":
            item["children"] = shapes(node, grouped=True)
        else:
            item["text"] = "\n".join("".join(n.text or "" for n in paragraph.findall(".//a:t", NS))
                                     for paragraph in node.findall(".//a:p", NS))
            styles = []
            for paragraph in node.findall(".//a:p", NS):
                default = paragraph.find("a:pPr/a:defRPr", NS)
                paragraph_props = paragraph.find("a:pPr", NS)
                level = int(paragraph_props.get("lvl","0")) if paragraph_props is not None else 0
                list_default = node.find(f"p:txBody/a:lstStyle/a:lvl{level+1}pPr/a:defRPr",NS)
                for run in [child for child in paragraph if local(child.tag) in {"r","fld"}]:
                    props = run.find("a:rPr", NS)
                    sources = [entry for entry in (props, default, list_default) if entry is not None]
                    def attr(name):
                        return next((entry.get(name) for entry in sources if entry.get(name) is not None), None)
                    font = next((child.get("typeface") for entry in sources
                                 for child in entry.findall("a:latin", NS)), None)
                    color = next((colors(fill) for entry in sources
                                  for fill in entry.findall("a:solidFill", NS)), None)
                    size, bold = attr("sz"), attr("b")
                    style = {"font":font,"sizePt":int(size)/100 if size else None,
                             "bold":bold in {"1","true"} if bold is not None else None,"color":color}
                    if style not in styles:
                        styles.append(style)
            if styles:
                item["styles"] = styles
            used = colors(node)
            if used:
                item["colors"] = used
        result.append(item)
    return result


def inspect(path):
    with ZipFile(path) as archive:
        presentation = part(archive, "ppt/presentation.xml")
        relationships = {node.get("Id"): node for node in part(archive, "ppt/_rels/presentation.xml.rels")}
        slides = []
        for entry in presentation.findall("p:sldIdLst/p:sldId", NS):
            relationship = relationships[entry.get(f"{{{NS['r']}}}id")]
            if relationship.get("TargetMode") == "External":
                raise ValueError("External slide targets are unsupported.")
            destination = relationship.get("Target")
            name = (destination.lstrip("/") if destination.startswith("/")
                    else posixpath.normpath(posixpath.join("ppt", destination)))
            if not name.startswith("ppt/slides/"):
                raise ValueError("Unexpected slide location.")
            slide = part(archive, name)
            slides.append({"number": len(slides) + 1, "xml":name, "colors": colors(slide),
                           "shapes": shapes(slide.find("p:cSld/p:spTree", NS))})
        fonts = []
        for entry in presentation.findall("p:embeddedFontLst/p:embeddedFont", NS):
            font = entry.find("p:font", NS)
            variants = []
            for variant in entry:
                rel = relationships.get(variant.get(f"{{{NS['r']}}}id"))
                if rel is not None and rel.get("TargetMode") != "External":
                    dest = rel.get("Target")
                    package_path = dest.lstrip("/") if dest.startswith("/") else posixpath.normpath("ppt/" + dest)
                    variants.append({"style": local(variant.tag), "present": package_path in archive.namelist()})
            fonts.append({"name": font.get("typeface") if font is not None else None, "variants": variants})
        themes = {}
        for name in archive.namelist():
            if name.startswith("ppt/theme/theme") and name.endswith(".xml"):
                scheme = part(archive, name).find(".//a:clrScheme", NS)
                if scheme is not None:
                    themes[name] = {local(child.tag): colors(child) for child in scheme}
        subset = presentation.get("saveSubsetFonts")
        return {"units": "EMU", "slideSize": attributes(presentation.find("p:sldSz", NS), ("cx", "cy")),
                "saveSubsetFonts": None if subset is None else subset in {"1", "true"},
                "embeddedFonts": fonts, "themeColors": themes, "styleNullMeans":"inherited or unspecified", "slides": slides}


def summary(deck):
    """Return structural evidence without slide text, names, or links."""
    size=deck["slideSize"]
    pages=[]
    for slide in deck["slides"]:
        row={"slide":slide["number"], "objects":0, "textObjects":0, "pictures":0,
             "connectors":0, "groups":0, "outsideSlide":0, "wordCount":0}
        def walk(items, nested=False):
            for item in items:
                kind=item["kind"]
                if not nested and size and item.get("xy") and item.get("wh"):
                    x,y=item["xy"]
                    w,h=item["wh"]
                    if x<0 or y<0 or x+w>size[0] or y+h>size[1]:
                        row["outsideSlide"]+=1
                if kind=="grpSp":
                    row["groups"]+=1
                    walk(item["children"],True)
                else:
                    row["objects"]+=1
                    row["pictures"]+=int(kind=="pic")
                    row["connectors"]+=int(kind=="cxnSp")
                    words=item.get("text","").split()
                    row["textObjects"]+=int(bool(words))
                    row["wordCount"]+=len(words)
        walk(slide["shapes"])
        row["pictureOnly"]=row["objects"]>0 and row["objects"]==row["pictures"]
        pages.append(row)
    return {"slideCount":len(pages),"slides":pages}


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input")
    parser.add_argument("--summary",action="store_true",help="Report counts only, without document text.")
    parser.add_argument("--expect-slides",type=int,help="Fail if the observed slide count differs.")
    args = parser.parse_args(arguments)
    try:
        deck=inspect(args.input)
        if args.expect_slides is not None and len(deck["slides"])!=args.expect_slides:
            raise ValueError(f"Expected {args.expect_slides} slides, found {len(deck['slides'])}.")
        print(json.dumps(summary(deck) if args.summary else deck, ensure_ascii=True, separators=(",", ":")))
    except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError) as error:
        parser.exit(1, f"PowerPoint inspection failed: {error}\n")


if __name__ == "__main__":
    main()
