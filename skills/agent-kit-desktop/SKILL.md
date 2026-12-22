---
name: agent-kit-desktop
description: Verified Windows desktop fallback for tasks beyond files, APIs, CLIs and browser.
---

Explicit CU/on-screen requests prioritize this skill. Open with open_app(name) after approval or launch(app) for aliases. Physical Esc stops; never click approval dialogs or improvise input scripts.

Visual: capture(hwnd=0,focus_hwnd=hwnd); verify foregroundProcess. Refocus via foreground(hwnd) or batch focus_hwnd. Images have pixel grids; use click marker/capture(region) for precision. Batch: click/pixel (button,clicks,expect), scroll/pixel/direction/amount, drag/start/end, keys/text, shortcut/key, paste/text, wait_ms/ms. Use expect for critical clicks (send, delete, publish, chat/button selection). Group stable gestures; reuse batch snapshots. Keys supports Unicode/newline/tab. Chat/web images: clipboard_image/path + ctrl+v before file dialogs. Honor loopWarning by changing strategy; LOOP_STOP or SESSION_LIMIT_REACHED: stop, report, ask before continuing. End batch(end_session=true,steps=[]). Silent native apps: capture(hwnd), ui_tree, invoke/name or set_value/name/text. Controls cached; multiply tree centers by snapshot scale.
