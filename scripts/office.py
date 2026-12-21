"""Supervised, serial Office COM conversion of one existing local document."""

import argparse
from contextlib import ExitStack, closing, contextmanager
import msvcrt
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
import win32print
from uuid import uuid4
import zipfile

from PIL import Image, ImageDraw, ImageFont, ImageOps
import psutil

from office_supervisor import PROGRAMS, Child, existing_office, record_office_pid, show, stop_child


ROOT = Path(__file__).resolve().parents[1]
FORMATS = {"word": (".docx", {".pdf"}), "excel": (".xlsx", {".xlsx",".pdf"}),
           "powerpoint": (".pptx", {".pdf", ".png"})}


@contextmanager
def serial_office():
    state = Path(os.environ.get("AGENT_KIT_STATE", ROOT / ".state"))
    state.mkdir(parents=True, exist_ok=True)
    with (state / "office.lock").open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("An Agent Kit Office operation is already running.") from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def verify(path):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        with path.open("rb") as output:
            if output.read(5) != b"%PDF-" or path.stat().st_size <= 100:
                raise RuntimeError("Office did not produce a readable PDF container.")
    elif suffix == ".png":
        with Image.open(path) as image:
            if image.format != "PNG" or min(image.size) < 1:
                raise RuntimeError("Office did not produce a PNG.")
            image.verify()
    else:
        with zipfile.ZipFile(path) as book:
            if "xl/workbook.xml" not in book.namelist() or book.testzip() is not None:
                raise RuntimeError("Office did not produce a valid XLSX container.")


def word(app, source, output, stack, identify):
    app.Visible = False
    app.DisplayAlerts = 0
    app.AutomationSecurity = 3
    show("word", "Open the document read-only")
    started = time.perf_counter()
    doc = app.Documents.Open(str(source), ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False)
    show("word", f"openSeconds={time.perf_counter() - started:.3f}")
    stack.callback(doc.Close, 0)
    identify(app, doc.Windows(1))
    show("word", "Export PDF")
    started = time.perf_counter()
    doc.ExportAsFixedFormat(str(output), 17)
    show("word", f"exportSeconds={time.perf_counter() - started:.3f}")


def excel(app, source, output, stack, identify, args):
    app.Visible = False
    app.DisplayAlerts = False
    app.AutomationSecurity = 3
    app.EnableEvents = False
    show("excel", "Open the workbook read-only without updating links")
    book = app.Workbooks.Open(str(source), UpdateLinks=0, ReadOnly=True, AddToMru=False)
    stack.callback(book.Close, False)
    identify(app)
    show("excel", "Rebuild calculation")
    app.Calculation = -4105
    app.CalculateFullRebuild()
    if output.suffix.lower() == ".pdf":
        select_excel_pdf_printer(app)
        if args.fit_width:
            show("excel", "Set fit-to-width print layout")
            for sheet in book.Worksheets:
                sheet.PageSetup.Zoom = False
                sheet.PageSetup.FitToPagesWide = args.fit_width
                sheet.PageSetup.FitToPagesTall = False
        show("excel", "Export PDF")
        book.ExportAsFixedFormat(0, str(output))
    else:
        book.SaveAs(str(output), FileFormat=51, AddToMru=False)


def select_excel_pdf_printer(app):
    """Use the local PDF driver inside this Excel instance only, when available."""
    before = printer_state()
    printer = "Microsoft Print to PDF"
    if before[0].casefold() == printer.casefold():
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows NT\CurrentVersion\Devices") as key:
            port = winreg.QueryValueEx(key, printer)[0].split(",")[-1].strip()
    except OSError:
        return
    if not re.fullmatch(r"Ne\d+:",port,re.IGNORECASE):
        return
    current = str(app.ActivePrinter)
    match = re.search(r"\s+(\S+)\s+\S+:$",current)
    if not match:
        raise RuntimeError("Cannot determine the Excel printer name syntax.")
    show("excel","Use local PDF printer within the isolated Excel instance")
    app.ActivePrinter = f"{printer} {match.group(1)} {port}"
    if printer_state() != before:
        raise RuntimeError("Windows default printer changed during Excel printer selection.")


def contact_sheet(files, dest):
    columns = min(2, len(files))
    rows = (len(files) + columns - 1) // columns
    with Image.open(files[0]) as first:
        tile_height = round(640 * first.height / first.width) + 48
    for file in files[1:]:
        with Image.open(file) as image:
            tile_height = max(tile_height,min(960,round(640*image.height/image.width)+48))
    tile_height = min(tile_height, 960)
    tile_width = 664
    sheet = Image.new("RGB", (columns * tile_width, rows * tile_height), "white")
    draw = ImageDraw.Draw(sheet)
    label_font = ImageFont.load_default(size=20)
    for index, file in enumerate(files):
        x, y = (index % columns) * tile_width, (index // columns) * tile_height
        with Image.open(file) as image:
            thumb = ImageOps.contain(image.convert("RGB"), (640, tile_height - 46), Image.Resampling.LANCZOS)
            left, top = x + (tile_width - thumb.width) // 2, y + 36
            sheet.paste(thumb, (left, top))
            draw.rectangle((left - 1, top - 1, left + thumb.width, top + thumb.height),
                           outline="#b0b0b0", width=1)
        slide = int(file.stem.rsplit("-", 1)[-1])
        label = "Page" if file.stem.startswith("page-") else "Slide"
        draw.text((x + 12, y + 8), f"{label} {slide}", fill="black", font=label_font)
    sheet.save(dest)


def powerpoint(app, source, output, stack, identify, args, attached=False):
    if not attached:
        app.DisplayAlerts = 1
        app.AutomationSecurity = 3
    show("powerpoint", "Open read-only with WithWindow=False")
    deck = app.Presentations.Open(str(source), -1, 0, 0)
    stack.callback(deck.Close)
    identify(app)
    if not args.slides and output.suffix.lower() == ".pdf":
        show("powerpoint", "Export PDF")
        deck.SaveCopyAs(str(output), 32)
    else:
        slides = (list(range(1, deck.Slides.Count + 1)) if args.slides == "all"
                  else [int(value) for value in args.slides.split(",")] if args.slides else [args.slide])
        if not slides or any(not 1 <= slide <= deck.Slides.Count for slide in slides):
            raise RuntimeError("A requested slide is outside the presentation.")
        page = deck.PageSetup
        width = 1200
        height = round(width * page.SlideHeight / page.SlideWidth)
        if args.slides:
            output.mkdir()
        files = []
        for slide in dict.fromkeys(slides):
            file = output / f"slide-{slide:03}.png" if args.slides else output
            show("powerpoint", f"Export slide {slide} to PNG")
            deck.Slides(slide).Export(str(file), "PNG", width, height)
            verify(file)
            files.append(file)
        if args.contact_sheet:
            contact_sheet(files, output / "contact-sheet.png")


def printer_device():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows NT\CurrentVersion\Windows") as key:
        return winreg.QueryValueEx(key, "Device")[0]


def printer_state():
    name = win32print.GetDefaultPrinter()
    handle = win32print.OpenPrinter(name)
    try:
        return name, win32print.GetPrinter(handle,2)["pPortName"], printer_device()
    finally:
        win32print.ClosePrinter(handle)


@contextmanager
def preserve_printer(application, enabled):
    before = printer_state() if enabled else None
    try:
        yield before
    finally:
        if enabled:
            unchanged = printer_state() == before
            show(application, f"defaultPrinterUnchanged={unchanged}")
            if not unchanged:
                raise RuntimeError("Windows default printer or its Device registry value changed.")


def open_attached(args, application, previous):
    if len(previous) != 1:
        raise RuntimeError("Multiple PowerPoint processes are open; cannot attach safely.")
    with zipfile.ZipFile(args.source) as archive:
        content_types = archive.read("[Content_Types].xml").lower()
        if b"macroenabled" in content_types or any("vbaproject" in n.lower() for n in archive.namelist()):
            raise RuntimeError("A shared PowerPoint session cannot open a macro-enabled fixture.")
    if not application.Presentations.Count:
        show("powerpoint", "Attached to the existing empty PowerPoint session")
    staging_copy = args.worker / f"attached-{uuid4().hex}.pptx"
    shutil.copyfile(args.source, staging_copy)
    # Unique path proves ownership even if the worker times out during Open.
    (args.worker / "attach-cleanup.txt").write_text(staging_copy.name, encoding="utf-8")
    with ExitStack() as stack:
        powerpoint(application, staging_copy, args.destination, stack, lambda *_: None, args, attached=True)


def cleanup_attached(directory):
    from win32com.client import GetActiveObject

    marker = directory / "attach-cleanup.txt"
    if not marker.is_file():
        return
    filename = marker.read_text(encoding="utf-8")
    if not re.fullmatch(r"attached-[a-f0-9]{32}\.pptx", filename):
        return
    owned = (directory / filename).resolve()
    app = GetActiveObject("PowerPoint.Application")
    for deck in app.Presentations:
        if Path(deck.FullName).resolve() == owned:
            deck.Close()
            break


def worker(args):
    from pywintypes import com_error
    from win32com.client import DispatchEx, GetActiveObject

    name = args.application
    program, executable = PROGRAMS[name]
    previous = existing_office(executable)
    if previous:
        if name == "powerpoint":
            show(name, "Attach to existing PowerPoint without changing application settings")
            open_attached(args, GetActiveObject(program), previous)
            return
        raise RuntimeError(f"An existing {name} session is open. Its documents were left alone.")
    show(name, "Create a separate COM instance")
    started = time.time()
    application = DispatchEx(program)
    identity = False
    caption = None
    collection = {"word": "Documents", "excel": "Workbooks", "powerpoint": "Presentations"}[name]

    def identify(*objects):
        nonlocal identity
        if not identity:
            identity = record_office_pid(args.worker, name, objects, caption, started, previous)

    def quit_if_owned():
        if identity and not getattr(application, collection).Count:
            show(name, "Quit the verified empty COM instance")
            application.Quit()

    with ExitStack() as stack:
        stack.callback(quit_if_owned)
        if getattr(application, collection).Count:
            raise RuntimeError("COM returned an instance with open documents.")
        identify(application)
        if not identity and name != "excel":
            try:
                previous_caption = application.Caption
                caption = f"Agent Kit {uuid4().hex}"
                application.Caption = caption
                stack.callback(setattr, application, "Caption", previous_caption)
                identify(application)
            except (AttributeError, com_error):
                pass
        arguments = (application, args.source, args.destination, stack, identify)
        if name == "powerpoint":
            powerpoint(*arguments, args)
        elif name == "excel":
            excel(*arguments, args)
        else:
            word(*arguments)
    if not args.slides:
        verify(args.destination)


def publish_batch(staged, destination, overwrite):
    if destination.exists() and not destination.is_dir():
        raise RuntimeError("Batch output must be a directory.")
    files = sorted(staged.glob("*.png"))
    if not files:
        raise RuntimeError("PowerPoint did not produce slide images.")
    for file in files:
        verify(file)
    for file in files:
        target = destination / file.name
        if target.exists() and (not overwrite or not target.is_file() or target.is_symlink()):
            raise RuntimeError(f"Cannot replace {target.name}.")
    destination.mkdir(exist_ok=True)
    backup = staged.parent / "previous"
    backup.mkdir()
    published = []
    try:
        for file in files:
            target = destination / file.name
            previous = backup / file.name
            if target.exists():
                if not overwrite:
                    raise FileExistsError(target)
                os.rename(target, previous)
            published.append((target, previous, False))
            os.rename(file, target)
            published[-1] = (target, previous, True)
    except BaseException:
        for target, previous, moved in reversed(published):
            if moved:
                target.unlink()
            if previous.is_file():
                os.rename(previous, target)
        raise
    return [target for target, _, _ in published]


def convert(args):
    if args.in_place:
        if args.application != "excel" or args.destination is not None:
            raise RuntimeError("--in-place is for Excel without a destination argument.")
        args.destination = args.source
    if args.destination is None:
        raise RuntimeError("Provide a destination.")
    if args.destination == args.source and not args.in_place:
        raise RuntimeError("Only Excel --in-place may replace the input.")
    if args.slides and args.application != "powerpoint":
        raise RuntimeError("--slides is for PowerPoint.")
    pdf_preview = args.contact_sheet and args.application in {"word","excel"} and args.destination.suffix.lower()==".pdf"
    if args.contact_sheet and not args.slides and not pdf_preview:
        raise RuntimeError("--contact-sheet requires --slides or a Word/Excel PDF output.")
    if args.fit_width and (args.application!="excel" or args.destination.suffix.lower()!=".pdf"):
        raise RuntimeError("--fit-width requires Excel PDF output.")
    if args.source.suffix.lower() != FORMATS[args.application][0] or (
            not args.slides and args.destination.suffix.lower() not in FORMATS[args.application][1]):
        raise RuntimeError("Unsupported Office input or output extension.")
    if not args.source.is_file() or (
            not args.slides and args.destination.exists() and not (args.overwrite or args.in_place)):
        raise RuntimeError("Provide an existing input and an available output path.")
    original = args.source.stat() if args.in_place else None
    args.destination.parent.mkdir(parents=True, exist_ok=True)
    with preserve_printer(args.application,args.application in {"word","excel"} and args.destination.suffix.lower()==".pdf") as default_printer, serial_office(), tempfile.TemporaryDirectory(prefix="office-", dir=args.destination.parent,
                                                      ignore_cleanup_errors=True) as staging:
        directory = Path(staging)
        temporary = directory / args.destination.name
        command = [sys.executable, "-B", "-u", __file__, args.application, str(args.source),
                   str(temporary), "--slide", str(args.slide), "--worker", str(directory)]
        if args.slides:
            command += ["--slides", args.slides]
        if args.contact_sheet:
            command += ["--contact-sheet"]
        if args.fit_width:
            command += ["--fit-width",str(args.fit_width)]
        shared = args.application == "powerpoint" and bool(existing_office("powerpnt.exe"))
        if shared:
            show("powerpoint", "Preserve all existing PowerPoint processes on timeout")
        process = subprocess.Popen(command, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            started = psutil.Process(process.pid).create_time()
        except psutil.NoSuchProcess:
            started = time.time()
        child = Child(args.application, process, started, time.monotonic() + args.timeout)
        try:
            status = process.wait(timeout=args.timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            try:
                if shared or (directory / "attach-cleanup.txt").is_file():
                    if process.poll() is None:
                        process.kill()
                    show("powerpoint", "Stopped only the worker; left the shared PowerPoint process running")
                else:
                    stop_child(directory, child, descendants=False)
            finally:
                if (directory / "attach-cleanup.txt").is_file():
                    try:
                        subprocess.run([sys.executable, "-B", __file__, "cleanup-attached", str(directory)],
                                       timeout=6, check=True)
                    except (subprocess.SubprocessError, OSError):
                        show("powerpoint", "Could not close the temporary deck; no shared Office process was killed")
            process.wait(timeout=5)
            raise RuntimeError("Office action interrupted or timed out; only verified probe PIDs were stopped.") from error
        if status:
            raise RuntimeError(f"Office worker failed with exit code {status}.")
        if default_printer is not None and printer_state()!=default_printer:
            raise RuntimeError("Printer state changed before publishing PDF.")
        outputs = [args.destination]
        if args.slides:
            outputs = publish_batch(temporary, args.destination, args.overwrite)
        else:
            verify(temporary)
            if pdf_preview:
                preview = args.destination.with_name(args.destination.stem+"-pages")
                staged = directory/"pages"
                render_pdf(temporary,staged,"all",True)
                outputs = publish_batch(staged,preview,args.overwrite) + outputs
            if original is not None:
                current = args.source.stat()
                if (current.st_size, current.st_mtime_ns, current.st_ino) != (
                        original.st_size, original.st_mtime_ns, original.st_ino):
                    raise RuntimeError("The workbook changed during recalculation. The current file was preserved.")
            if args.overwrite or args.in_place:
                os.replace(temporary, args.destination)
            else:
                os.rename(temporary, args.destination)
    for output in outputs:
        show(args.application, f"Verified {output}")


def render_pdf(source, destination, pages, sheet):
    import pypdfium2 as pdfium
    destination.mkdir()
    with closing(pdfium.PdfDocument(str(source))) as document:
        selected = list(range(1,len(document)+1)) if pages=="all" else [int(n) for n in pages.split(",")]
        if not selected or min(selected)<1 or max(selected)>len(document):
            raise ValueError("Requested page is outside the PDF.")
        files=[]
        for number in dict.fromkeys(selected):
            with closing(document[number-1]) as page:
                bitmap=page.render(scale=min(1200/page.get_width(),1800/page.get_height()))
                try:
                    file=destination/f"page-{number:03}.png"
                    bitmap.to_pil().save(file)
                    files.append(file)
                finally:
                    bitmap.close()
    if sheet:
        contact_sheet(files,destination/"contact-sheet.png")


def render_command(arguments):
    parser=argparse.ArgumentParser()
    parser.add_argument("source",type=lambda value:Path(value).resolve())
    parser.add_argument("destination",type=lambda value:Path(value).resolve())
    parser.add_argument("--pages",default="all",type=lambda value:value if re.fullmatch(r"all|[1-9]\d*(,[1-9]\d*)*",value) else parser.error("Invalid pages"))
    parser.add_argument("--overwrite",action="store_true")
    parser.add_argument("--contact-sheet",action="store_true")
    args=parser.parse_args(arguments)
    args.destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.destination.parent,prefix="pdf-") as directory:
        staged=Path(directory)/"pages"
        render_pdf(args.source,staged,args.pages,args.contact_sheet)
        for output in publish_batch(staged,args.destination,args.overwrite):
            show("render-pdf",f"Verified {output}")


def main():
    if sys.argv[1:2] == ["render-pdf"]:
        return render_command(sys.argv[2:])
    if sys.argv[1:2] == ["cleanup-attached"]:
        return cleanup_attached(Path(sys.argv[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", choices=FORMATS)
    parser.add_argument("source", type=lambda value: Path(value).resolve())
    parser.add_argument("destination", nargs="?", type=lambda value: Path(value).resolve())
    parser.add_argument("--slide", type=int, default=1)
    parser.add_argument("--slides", type=lambda value: value if re.fullmatch(r"all|[1-9]\d*(,[1-9]\d*)*", value)
                        else parser.error("--slides expects all or comma-separated slide numbers"))
    parser.add_argument("--contact-sheet", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--in-place", action="store_true")
    parser.add_argument("--fit-width",type=int,choices=range(1,11))
    parser.add_argument("--timeout", type=int)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.timeout is None:
        args.timeout = 120 if args.application == "word" else 60
    if not 5 <= args.timeout <= 180:
        parser.error("--timeout must be between 5 and 180 seconds.")
    try:
        if args.worker:
            worker(args)
        else:
            convert(args)
    except Exception as error:
        parser.exit(1, f"{type(error).__name__}: {error}\n")


if __name__ == "__main__":
    main()
