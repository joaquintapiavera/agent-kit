# Changelog

All notable changes to Agent Kit are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and version numbers follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.13.0]

- Prioritize requested CU and native routes, preserve user restrictions and limit retries.
- Skip optional accessibility lookups for reversible pixel batches on request. Validate later coordinates and paste text before input.
- Preserve clean references on first-step label mismatch, account for partial clicks and return inspection evidence on visual wait timeout.
- Inspect DOCX, XLSX, PPTX and HTML files together with count-only local reports.

## [0.12.0]

- Support full-screen conditional waits, optional unchanged-image reuse, phase timings and explicit focus recovery.
- Bound start and repeat clicks together, report oversized batches before input and keep progress across planning gaps.
- Capture small regions directly on single-monitor desktops and report text-free PowerPoint structure summaries.

## [0.11.0]

- Add bounded visual search, repeated toggles, progress checks and conditional waits to batch.
- Retry one transient unnamed UIA pane and recover practice circles from local changes within the captured field.
- Distinguish missing practice targets explicitly and prefer the complete playfield before starting.

## [0.10.0]

- Track moving practice circles locally in a bounded repeat_targets batch with foreground checks and Esc cancellation.
- Route aim practice to the desktop skill and expose local broker and detection timings.
- Resolve native and image crop coordinates, omit unnecessary grids and adapt JPEG quality near the inline budget.

## [0.9.0]

- Add optional compact visual replies and prefer region reuse in the desktop skill.
- Reduce repeated frame work and skip progress fingerprinting on session close.
- Bound idle point workers, tighten Escape and clipboard cancellation, and verify window ownership and geometry.
- Rotate expired broker snapshots without touching unrelated files.

## [0.8.0] - 2026-12-22

- Reuse a bounded UI Automation point worker between clicks, with automatic recovery.
- Compare and annotate clean frames in memory, with adaptive stabilization for single clicks.
- Preserve screen regions between batches and target 9000-byte JPEGs at quality 75, 60 or 45.

## [0.7.0] - 2026-12-22

- Add optional pixel rulers and subtle grid guides to capture and batch display images.
- Report UI Automation elements under clicks and abort remaining batch steps when an expected control does not match.
- Preserve raw frame comparison, snapshot transforms, and the ten-tool broker.

## [0.6.0] - 2026-12-22

- Allow guarded input in same-process and root-owned modal windows, with structured target diagnostics.
- Add batch image clipboard support and Chrome tab shortcuts.
- Reuse batch snapshots and retain the ten-tool broker.

## [0.5.1] - 2026-12-21

Initial public-release candidate. Earlier versions were developed and validated locally.

### Changed

- Use Antigravity's native completion and permission notifications.
- Register the custom security notification identity with the display name Agent Kit.
- Document installation, rollback, local security boundaries, tools, skills and the context budget.

### Removed

- Remove the Stop handler and its custom completion notifications to prevent duplicate cards.

### Fixed

- Preserve the existing explicit allow/deny behavior, fail-open handling and full-log recovery while removing the completion hook.

## [0.5.0] - 2026-12-21

### Added

- Native Windows WinRT notifications, foreground suppression, distinct event tags, expiration and optional silent mode.
- PreToolUse command guard, PostToolUse log compaction and an initial Stop completion handler.
- Transparent PNG plugin and notification icon.

### Changed

- Include hooks and notification assets in the verified installer bundle.

## [0.4.6] - 2026-12-21

### Changed

- Consolidate the local Windows desktop workflow around ten broker tools and four skills.
- Retain a bounded, low-context desktop interface with native Unicode input, snapshot verification and physical Escape cancellation.
- Preserve lazy Figma integration and independent global MCP configuration.

## Earlier local development (0.3.x–0.4.x)

### Added

- Portable workspace rules and the native Antigravity plugin structure.
- Guarded Windows desktop MCP, UI Automation, visual interaction feedback and bounded sessions.
- Office automation with supervised exports, workbook recalculation and file previews.
- Browser routing, local Git inspection and release-preparation workflows.
- Locked runtime provisioning and backup-aware installation and uninstallation.
