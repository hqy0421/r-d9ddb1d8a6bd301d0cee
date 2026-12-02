# FolioImpose

A desktop workbench for imposing an approved manuscript into nested single-fold booklets. The bundled job and artwork are synthetic. The app uses Python 3.11 and the standard library. Install Tk with your Python distribution if it is packaged separately (for example, `python3-tk` on Debian). Run from the repository root.

```text
python -B -m folioimpose
python -B -m unittest discover -s tests -v
```

A graphical desktop is required for the app. The tests run without a display or network.

## Review and release the sample

1. Select **Tide Window** in the approved manuscript. It belongs to signature 1, sheet 2, front right. Switch to **Back** and **Folded** to inspect the reverse and the binding order.
2. Use **Sign signature** for signature 1 and signature 2. The latter contains logical pages 9–11 followed by five padding slots.
3. Select logical page 3 and use **Replace selected page** with `samples/tide-window-r2.json`. Page 3 remains in front right on the second sheet. Signature 1 requires a new proof. Signature 2 keeps its approval. **Proof history** opens the original signed artwork and paper geometry. **Current layout** returns to the live project.
4. Sign signature 1 again, review **Preflight**, then choose **Export press package**. The resulting ZIP contains artwork in `imposed.ps` together with real slitter cut lines and the associated signed geometry in `manifest.json`. Save the working state with **Save as** and reopen the JSON project later.
5. The alternate material `samples/wide-tide-map-r3.json` exceeds its printable panel and causes preflight to block approval and export. **Paper & fold** lets you change dimensions, edge allowance, device turnover, signature capacity and the cutting-device limits (cut line width, gripper depth/edge, protective fold-edge width).

## Slitter cut lines and no-ink zones

Every finished trim rectangle (`Placement.trim`) produces the four actual cut edges of that panel. The planner in `folioimpose/cutlines.py` is the single source of truth shared by the canvas, preflight, signing, PostScript rendering and the manifest, so the screen and the released package always return the same verdict.

- **Generated cut lines.** Each trimmed placement emits up to four axis-aligned `CutLine` records with stable ids `S{signature}-{sheet}-{front|back}-{L|R}-{top|bottom|left|right}` and a shared `physical_id` (`edge-S{signature}-{sheet}-{L|R}-{edge}`). The front and back film instances of one physical trim edge carry the same `physical_id` and identical millimetre geometry, so the two separations correspond to the same physical cut edge.
- **Device no-ink zones.** Two forbidden zones are modelled in the same top-left millimetre frame as the sheet: the device **gripper** band (`gripper`, default 12 mm on the top edge; edge selectable top/bottom/left/right) and the book-spine **protective fold edge** (`fold_guard`, default 10 mm centred on the fold at `Stock.width / 2`; set to 0 to disable).
- **Stroke-width boundary rule.** A line conflicts when its ink footprint — the centreline expanded perpendicular by `line_width / 2` — intersects a zone's closed rectangle (`MM_EPS` tolerance). Touching counts, including the sharp case where the centre is exactly at (or 0.5 mm inside) the allowed boundary while the stroke edge reaches or crosses it. For example a 2 mm line whose centre is at y = 20.5 mm against a gripper band `[0, 20]` has its ink edge at 19.5 mm and penetrates 0.5 mm: the canvas marks `S1-1-front-R-top` red and the release path blocks it with the same line and zone ids.
- **Hard interception.** Any conflict adds a `cut-conflict` preflight finding, makes **Sign signature** raise, and makes **Export press package** raise before writing the ZIP; an existing target file is left byte-for-byte untouched. A trimmed side that somehow has no planned lines raises a `cut-missing` finding instead of releasing a sheet with missing cuts. The PostScript still emits every planned line (conflicting ones included, as diagnostic geometry), but the gate prevents the package from being released.
- **Desktop traceability and recovery.** The canvas draws zones as hatched bands and cut lines in steel blue; conflicting lines get a red halo/core, a `BLOCKED <line-id>` label and the status bar reports `Cut lines N · M BLOCKED conflict(s)`. **Preflight** lists each objection with its line and zone ids; double-clicking (or selecting and choosing **Locate selected on canvas**) switches the sheet/side selectors, highlights the exact zone and line with purple focus marks and scrolls the view. Clicking a drawn cut line or zone opens the same preflight dialog focused on that object. To recover, open **Paper & fold**, re-select paper (larger stock moves the trim away from the gripper) or tighten the device limits, choose **Reimpose**, then sign the new layout and export.
- **Package data.** `manifest.json` gains top-level `press` (the active `CuttingSpec`), `cut_lines` (all records with coordinates, width, orientation and physical edge), `no_ink_zones`, `cut_conflicts` (with penetration and overlap boxes) and `cutting.plans`; each `signatures[].sheets[]` also carries `cut_lines.front/back`. `imposed.ps` emits `%CutLinesBegin … %CutLinesEnd` sections per page with `% cutline id=… physical_edge=…` comments and real `setlinewidth`/`moveto`/`lineto` strokes in the same mm user units as the panels.
- **Headless check.** `python -B -m folioimpose <project>.json --cut-check` evaluates every signature and prints line/zone/conflict counts; it exits non-zero when any cut-line conflict exists (useful in CI). The cutting settings are stored under the optional project `"press"` key (legacy projects and device keys embedded in `"stock"` are accepted and default to `CuttingSpec()`), and the project `format` stays `1`.

## Project and press conventions

- V1 JSON projects embed the logical pages, current stock, signed history and the active approval digests. `samples/field-notes-v1-proof-history.json` is a V1 fixture with an active signature 2 proof and a superseded signature 1 proof after changing p03 to r2.
- The device convention starts with the laid-flat front face, origin at top left. Long turnover uses a vertical flip axis. Short turnover uses the horizontal flip axis, so viewing the reverse uses swapped slots and 180° artwork rotation relative to long turnover.
- Printed artwork is synthetic printable ASCII. The PostScript emits each sheet's front then back at media size. Feed orientation follows the manifest's turnover setting. Review duplex and media setup with the press operator.
- The sheet's fold bisects the stock. Trim is centered in the printable half after accounting for the outside allowance. The manifest uses top-left millimetres. PostScript converts them to bottom-left coordinates in printer points.
- Each binding slot appears once on a physical side. Unused end slots are padding. An edit invalidates each changed signature until it is signed again. The last approved artwork remains available in proof history, including after saving and reopening.
