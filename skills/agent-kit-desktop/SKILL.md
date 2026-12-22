---
name: agent-kit-desktop
description: Use the verified Windows desktop fallback when files, APIs, CLIs and browser access cannot finish a task.
---

If explicitly asked for Computer Use/CU/on-screen interaction, prioritize this skill over MCPs, APIs or CLIs. Open apps directly with open_app(name) after approval; launch(app) for aliases. Physical Esc stops actions; never click approval dialogs or improvise input scripts.

For visual apps start capture(hwnd=0,focus_hwnd=opened hwnd); verify foregroundProcess before acting. Refocus via foreground(hwnd) or batch focus_hwnd when covered. Batch steps: click/pixel (button,clicks), scroll/pixel/direction/amount, drag/start/end, keys/text, shortcut/key, paste/text, wait_ms/ms. Group stable gestures; reuse batch snapshots. Correct coordinates with click marker/capture(region). Keys supports Unicode, newline/tab. For chat/web images prefer clipboard_image/path + ctrl+v before file dialogs. Honor loopWarning by changing strategy; LOOP_STOP or SESSION_LIMIT_REACHED means stop, report and ask before continuing. Always close with batch(end_session=true,steps=[]). For silent native apps use capture(hwnd), ui_tree, invoke/name or set_value/name/text. Controls are cached; multiply native tree centers by snapshot scale.
