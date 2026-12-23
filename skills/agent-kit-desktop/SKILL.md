---
name: agent-kit-desktop
description: Windows CU, Chrome, aim practice.
---

Use launch(app) or approved open_app(name). Esc stops. Never click approvals, solve CAPTCHAs or script input.

capture(focus_hwnd), compact=true. Verify foregroundProcess. Split batches at verified boundaries, maximum 20 steps including waits. Reuse IDs and images, image_mode=changes. Read offloaded images once if needed. Recapture after moves. Group stable gestures. For loading finish with wait_until(condition=changed or stable,timeout_ms=3000,watch optional). Avoid fixed sleeps. Crop repeated reversible controls for find_visual, repeat_visual or click_until. Pass focus_hwnd for guarded recovery. For aim practice crop full field, require visualTarget, repeat_targets(count remaining, start=true only for unscored start). Verify score, not just clicksSent.

Use expect for critical clicks. Images: clipboard_image then ctrl+v. Change strategy on loopWarning. LOOP_STOP or SESSION_LIMIT_REACHED: stop, report, ask. Only after final verification end batch(snapshot=id,end_session=true,steps=[]). Native apps: capture(hwnd), ui_tree, invoke or set_value. Multiply tree centers by snapshot scale.
