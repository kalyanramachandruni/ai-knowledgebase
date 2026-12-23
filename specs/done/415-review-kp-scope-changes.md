# 415 — Review KP Scope Changes Before Compile

## Context
After scoring pages against a product brief, users need to understand the impact on an existing KP before triggering a compile. Specifically: which pages currently in the KP would be removed from scope, which new pages would be added, and which existing pages continue. This prevents accidental scope reduction or bloat.

## Data model
No new DB changes. All data is derived client-side from existing state:
- `selectedWebPages[sourceId]` — Set of page IDs selected for the next compile (post-scoring)
- `selectedKpStatus[sourceId]` — Map of `page_id → "compiled" | "not_relevant" | "none"` for the selected existing product
- `srcPages` / `filteredPages` — for page title + URL lookup

## Frontend

### Trigger
A **"Review Changes"** button appears to the left of the Step 2 compile button when both conditions hold:
- `compileScoredApplied[sourceId]` is true (scoring has been applied)
- `selectedKpStatus[sourceId]` has at least one `"compiled"` entry (an existing KP is selected)

### Computation (purely derived, no API call)
Given `selected = selectedWebPages[sourceId]` and `kpStatus = selectedKpStatus[sourceId]`:
- **Newly added** — pages in `selected` where `kpStatus[pageId] !== "compiled"` (not currently in the KP)
- **Deleted (de-scoped)** — pages where `kpStatus[pageId] === "compiled"` AND `pageId NOT in selected` (currently in KP, not selected)
- **Continuing** — pages in `selected` where `kpStatus[pageId] === "compiled"` (currently in KP and still selected)

### Modal
Full-screen overlay, centred panel (max-w-2xl). Three collapsible sections with counts in the header:
1. **Newly added** (green) — pages entering the KP
2. **De-scoped / removed** (red) — pages leaving the KP
3. **Continuing** (gray) — pages staying in the KP

Each row: page title (truncated) + URL in monospace. Empty sections show "None".

Close button at top-right. No action buttons in the modal — it is read-only. The user returns to the form to compile or adjust.

## Acceptance criteria
- [x] "Review Changes" button appears only when scoring is applied AND an existing product key is selected
- [x] Modal shows correct Newly added, De-scoped, and Continuing page lists
- [x] Each row displays page title and URL
- [x] Empty sections display "None" message
- [x] Modal closes on close button or Escape key
- [x] No API calls triggered by opening the modal

## Out of scope
- Saving or applying scope changes directly from the modal
- Showing diff of KP content (process steps, rules) — only page-level scope
- Handling products with no prior compile session
