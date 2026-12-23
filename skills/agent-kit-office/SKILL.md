---
name: agent-kit-office
description: Word, Excel, PowerPoint, PDF.
---

Resolve ../../scripts/run.py. Use locked python run.py python SCRIPT.py for dependencies. Host: python run.py office word|excel|powerpoint. Use BypassSandbox: true only when sandboxed and the terminal tool exposes it. Use openpyxl, python-docx or python-pptx for authoring.

In sandbox use run.py office inspect-pptx INPUT.pptx --summary --expect-slides N for counts. Inspect templates before editing a copy. Verify imported elements in destination before claiming editability. Host: word INPUT.docx OUT.pdf --contact-sheet; excel INPUT.xlsx --in-place or OUT.pdf --fit-width 1 --contact-sheet; powerpoint INPUT.pptx OUTDIR --slides all --overwrite --contact-sheet; render-pdf INPUT.pdf OUTDIR --pages all --overwrite --contact-sheet. Read contact-sheet.png first, individual images only for detail. Batch structural checks: python run.py verify FILE... (xlsx/docx/pptx/html). Recalculate Excel separately. Limit polish to two passes.
