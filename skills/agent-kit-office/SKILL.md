---
name: agent-kit-office
description: Recalculate XLSX, export Word/Excel PDF or PowerPoint through supervised COM, and render-pdf previews.
---

Resolve ../../scripts/run.py. Run python run.py python SCRIPT.py and python run.py office word|excel|powerpoint on the host. Use BypassSandbox: true only when sandboxed and the terminal tool exposes it. Use openpyxl, python-docx or python-pptx for authoring.

In sandbox use run.py office inspect-pptx INPUT.pptx --summary --expect-slides N for counts. Inspect templates before editing a copy. Verify imported elements in destination before claiming editability. Host: word INPUT.docx OUT.pdf --contact-sheet; excel INPUT.xlsx --in-place or OUT.pdf --fit-width 1 --contact-sheet; powerpoint INPUT.pptx OUTDIR --slides all --overwrite --contact-sheet; render-pdf INPUT.pdf OUTDIR --pages all --overwrite --contact-sheet. Read contact-sheet.png first, individual images only for detail. Verify Excel formulas. Use edit_file for focused fixes; limit visual polish to two passes.
