---
name: agent-kit-desktop
description: Windows CU, Chrome, aim practice.
---

launch(app) or approved open_app(name). Esc stops. Never click approvals, solve CAPTCHAs or script input.

compact=true. capture(focus_hwnd=hwnd), verify foregroundProcess. Batch image pixels, reuse IDs, recapture after moves. click/pixel, scroll/pixel/direction/amount, drag/start/end, keys/text, shortcut/key, paste/text. For reversible work crop via capture(region), then find_visual or repeat_visual on identical toggles, wait_until for changes, click_until for named controls with progress. Practice only: crop entire field before starting. Only with visualTarget use a sole repeat_targets step (count remaining, max 20). Otherwise inspect, never retry blindly. Verify score.

Use expect for critical clicks. Images: clipboard_image + ctrl+v. Change strategy on loopWarning. LOOP_STOP or SESSION_LIMIT_REACHED: stop, report, ask. End batch(snapshot=id,end_session=true,steps=[]). Native: capture(hwnd), ui_tree, invoke or set_value. Multiply tree centers by snapshot scale.
