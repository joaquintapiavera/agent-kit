---
name: agent-kit-desktop
description: Windows GUI, CU, existing Chrome, aim practice.
---

Use launch(app) or approved open_app(name). Physical Esc stops. Never click approvals or script input.

Use compact=true. capture(focus_hwnd=hwnd), verify foregroundProcess. Use image pixels, recapture after moves. For moving practice circles automatically capture(region) tightly around playfield. Given visualTarget, batch once with sole step {"action":"repeat_targets","count":N} (max 20 requested clicks). Verify score. Never use on controls or CAPTCHAs.

Batch stable gestures, reuse IDs. click/pixel (button,clicks,expect), scroll/pixel/direction/amount, drag/start/end, keys/text, shortcut/key, paste/text, wait_ms/ms. Use expect for critical clicks. Images: clipboard_image/path + ctrl+v. Change strategy on loopWarning. LOOP_STOP or SESSION_LIMIT_REACHED: stop, report, ask before continuing. End batch(snapshot=last_id,end_session=true,steps=[]). Native apps: capture(hwnd), ui_tree, invoke/name or set_value/name/text. Multiply tree centers by snapshot scale.
