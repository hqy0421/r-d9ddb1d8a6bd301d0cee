"""Slitter cut-line planning and no-ink zone enforcement.

Coordinates are millimetres in the laid-flat sheet frame used by
:mod:`folioimpose.imposition`: origin at the top left, ``x`` running to
the right and ``y`` down. The sheet fold (the book spine / protective
fold edge) is the vertical line ``Stock.width / 2``; the press/slitter
gripper clamps one sheet edge and leaves a no-ink band.

A cut line is a centreline segment *plus* its ink stroke width. Conflict
detection tests the full ink footprint (the centreline inflated by
``width / 2``, perpendicular to the segment). This is the one predicate
used by the desktop canvas and by the PostScript/manifest release path,
so a line whose centre sits exactly on the allowed side of a zone
boundary is blocked everywhere when its ink edge reaches the no-ink
zone.
"""

from dataclasses import dataclass
import math
from typing import Any, Iterable

from .manuscript import identifier

# Geometry tolerance in millimetres. Far below any press dimension.
MM_EPS = 1e-9

# Zone kinds (also used as stable zone ids).
GRIPPER = "gripper"
FOLD_GUARD = "fold_guard"

# Sheet edges / trim-edge roles.
TOP = "top"
BOTTOM = "bottom"
LEFT = "left"
RIGHT = "right"
EDGES = (TOP, BOTTOM, LEFT, RIGHT)
GRIPPER_EDGES = (TOP, BOTTOM, LEFT, RIGHT)

HORIZONTAL = "horizontal"
VERTICAL = "vertical"

SIDES = ("front", "back")

# Human labels kept next to the stable ids so the desktop can point at
# the exact device zone a finding refers to.
ZONE_LABELS = {
    GRIPPER: "Device gripper no-ink band",
    FOLD_GUARD: "Protective fold edge (book spine) no-ink band",
}


def _number(value: Any, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number in millimetres")
    result = float(value)
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f"{label} must be between {minimum:g} and {maximum:g} mm")
    return result


@dataclass(frozen=True)
class CuttingSpec:
    """Device cutting limits shared by the canvas and the release path.

    ``line_width`` is the ink width of every generated cut line.
    ``gripper_depth`` is the width of the gripper no-ink band measured
    inward from ``gripper_edge``. ``fold_guard_width`` is the total width
    of the protective fold-edge band centred on the sheet fold.
    """

    line_width: float = 0.5
    gripper_depth: float = 12.0
    gripper_edge: str = TOP
    fold_guard_width: float = 10.0
    enabled: bool = True

    @classmethod
    def default(cls) -> "CuttingSpec":
        return cls()

    @classmethod
    def read(cls, record: Any) -> "CuttingSpec":
        if record is None:
            return cls()
        if isinstance(record, CuttingSpec):
            return record
        if not isinstance(record, dict):
            raise ValueError("Press cutting settings must be an object")

        # Accept wrapped forms such as {"spec": {...}} or {"press": {...}}.
        for wrapper in ("spec", "config", "press", "cutting", "device"):
            inner = record.get(wrapper)
            if isinstance(inner, dict) and any(
                key in inner for key in (
                    "line_width", "stroke_width", "gripper_depth", "gripper_width",
                    "gripper", "fold_guard", "spine_guard", "fold_guard_width",
                )
            ):
                record = inner
                break

        gripper = record.get("gripper")
        if not isinstance(gripper, dict):
            gripper = {}
        fold = record.get("fold_guard")
        if not isinstance(fold, dict):
            fold = record.get("spine_guard")
        if not isinstance(fold, dict):
            fold = record.get("fold", {})
        if not isinstance(fold, dict):
            fold = {}

        def pick(keys: Iterable[str], fallback: Any = None) -> Any:
            for key in keys:
                if key in record and record[key] is not None:
                    return record[key]
            for key in keys:
                if key in gripper and gripper[key] is not None:
                    return gripper[key]
            for key in keys:
                if key in fold and fold[key] is not None:
                    return fold[key]
            return fallback

        line_width = _number(
            pick(("line_width", "stroke_width", "line_weight", "cut_line_width", "width"), 0.5),
            "Cut line width", 0.01, 100.0,
        )
        gripper_depth = _number(
            pick(("gripper_depth", "gripper_width", "gripper_margin", "clamp_depth", "depth"), 12.0),
            "Gripper depth", 0.0, 4000.0,
        )
        fold_width = _number(
            pick(("fold_guard_width", "fold_guard", "spine_guard_width", "spine_width",
                  "fold_width", "guard_width", "width"), 10.0),
            "Fold guard width", 0.0, 4000.0,
        )
        edge = pick(("gripper_edge", "gripper_side", "feed_edge", "edge"), TOP)
        edge = identifier(str(edge), "Gripper edge")
        if edge not in GRIPPER_EDGES:
            raise ValueError("Gripper edge must be top, bottom, left or right")
        enabled = record.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("Cutting enforcement enabled flag must be true or false")
        return cls(
            line_width=line_width,
            gripper_depth=gripper_depth,
            gripper_edge=edge,
            fold_guard_width=fold_width,
            enabled=enabled,
        )

    def record(self) -> dict[str, Any]:
        return {
            "line_width": self.line_width,
            "gripper_depth": self.gripper_depth,
            "gripper_edge": self.gripper_edge,
            "fold_guard_width": self.fold_guard_width,
            "enabled": self.enabled,
        }


# Common aliases for the device configuration.
PressConfig = CuttingSpec
CuttingConfig = CuttingSpec
CutLineConfig = CuttingSpec
DeviceConfig = CuttingSpec
PressDevice = CuttingSpec


@dataclass(frozen=True)
class NoInkZone:
    """A rectangular no-ink area in top-left millimetre sheet coordinates."""

    id: str
    kind: str
    label: str
    rect: Any  # folioimpose.imposition.Rect
    edge: str | None = None

    def record(self) -> dict[str, Any]:
        rect = self.rect
        return {
            "id": self.id,
            "zone_id": self.id,
            "kind": self.kind,
            "type": self.kind,
            "label": self.label,
            "edge": self.edge,
            "rect": {"x": rect.x, "y": rect.y, "width": rect.width, "height": rect.height},
        }


ForbiddenZone = NoInkZone
RestrictedZone = NoInkZone
InkFreeZone = NoInkZone


@dataclass(frozen=True)
class CutLine:
    """One centreline cut guide on one film side.

    ``physical_id`` is the identity of the same physical trim edge on the
    sheet; the front and back instances of a sheet edge share it.
    Coordinates are the side's top-left millimetre frame used by the
    manifest and the canvas.
    """

    id: str
    signature: int
    sheet: int
    side: str
    panel: str
    edge: str
    physical_id: str
    orientation: str
    x1: float
    y1: float
    x2: float
    y2: float
    width: float
    logical_page: int | None = None
    revision: str | None = None

    def record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "line_id": self.id,
            "signature": self.signature,
            "sheet": self.sheet,
            "side": self.side,
            "panel": self.panel,
            "edge": self.edge,
            "physical_edge": self.physical_id,
            "edge_id": self.physical_id,
            "physical_edge_id": self.physical_id,
            "orientation": self.orientation,
            "from": {"x": self.x1, "y": self.y1},
            "to": {"x": self.x2, "y": self.y2},
            "x1": self.x1, "y1": self.y1, "x2": self.x2, "y2": self.y2,
            "width": self.width,
            "line_width": self.width,
            "logical_page": self.logical_page,
            "revision": self.revision,
        }


SlitLine = CutLine
CutMark = CutLine
CutGuide = CutLine


@dataclass(frozen=True)
class CutConflict:
    """A cut line (including its stroke footprint) touching a no-ink zone."""

    line: CutLine
    zone: NoInkZone
    overlap: tuple[float, float, float, float]

    @property
    def id(self) -> str:
        return f"{self.line.id}~{self.zone.id}"

    @property
    def penetration_mm(self) -> float:
        """Stroke extent (mm) lying inside the zone, perpendicular to the line."""
        ox0, oy0, ox1, oy1 = self.overlap
        if self.line.orientation == HORIZONTAL:
            return max(0.0, oy1 - oy0)
        return max(0.0, ox1 - ox0)

    @property
    def message(self) -> str:
        line, zone = self.line, self.zone
        return (
            f"Cut line {line.id} (signature {line.signature}, sheet {line.sheet}, "
            f"{line.side} {line.panel} {line.edge}, {line.orientation}, "
            f"{line.width:g} mm stroke) ink edge touches {zone.label} "
            f"('{zone.id}'); keep the full stroke footprint outside the no-ink zone"
        )


LineConflict = CutConflict
CutViolation = CutConflict


@dataclass(frozen=True)
class CuttingPlan:
    """The complete cut-line plan and conflict result for one signature."""

    signature: Any
    spec: CuttingSpec
    zones: tuple[NoInkZone, ...]
    lines: tuple[CutLine, ...]
    conflicts: tuple[CutConflict, ...]

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts)

    def lines_for(self, sheet_number: int, side: str) -> tuple[CutLine, ...]:
        return tuple(line for line in self.lines if line.sheet == sheet_number and line.side == side)

    def zone(self, zone_id: str) -> NoInkZone | None:
        return next((zone for zone in self.zones if zone.id == zone_id), None)

    def line(self, line_id: str) -> CutLine | None:
        return next((line for line in self.lines if line.id == line_id), None)

    def conflicts_for_line(self, line_id: str) -> tuple[CutConflict, ...]:
        return tuple(conflict for conflict in self.conflicts if conflict.line.id == line_id)

    def counterpart_lines(self, line: CutLine) -> tuple[CutLine, ...]:
        """Other film-side instances of the same physical trim edge."""
        return tuple(
            candidate for candidate in self.lines
            if candidate.physical_id == line.physical_id and candidate.id != line.id
        )

    def physical_edges(self) -> tuple[dict[str, Any], ...]:
        groups: dict[str, dict[str, Any]] = {}
        for line in self.lines:
            group = groups.setdefault(line.physical_id, {
                "id": line.physical_id,
                "signature": line.signature,
                "sheet": line.sheet,
                "panel": line.panel,
                "edge": line.edge,
                "orientation": line.orientation,
                "front": [],
                "back": [],
                "coordinates": [],
            })
            group[line.side].append(line.id)
            group["coordinates"].append({
                "side": line.side,
                "from": {"x": line.x1, "y": line.y1},
                "to": {"x": line.x2, "y": line.y2},
                "width": line.width,
            })
        return tuple(groups[k] for k in sorted(groups))

    def record(self) -> dict[str, Any]:
        return {
            "number": self.signature.number,
            "spec": self.spec.record(),
            "zones": [zone.record() for zone in self.zones],
            "lines": [line.record() for line in self.lines],
            "physical_edges": list(self.physical_edges()),
            "conflicts": [
                {
                    "id": conflict.id,
                    "line_id": conflict.line.id,
                    "zone_id": conflict.zone.id,
                    "message": conflict.message,
                    "penetration_mm": round(conflict.penetration_mm, 6),
                    "overlap": {
                        "x": conflict.overlap[0], "y": conflict.overlap[1],
                        "width": conflict.overlap[2] - conflict.overlap[0],
                        "height": conflict.overlap[3] - conflict.overlap[1],
                    },
                }
                for conflict in self.conflicts
            ],
        }


CutPlan = CuttingPlan
CutLinePlan = CuttingPlan


# ---------------------------------------------------------------------------
# Geometry primitives
# ---------------------------------------------------------------------------

def line_box(line: CutLine) -> tuple[float, float, float, float]:
    """Axis-aligned ink footprint ``(min_x, min_y, max_x, max_y)``."""
    half = line.width / 2.0
    if line.orientation == HORIZONTAL:
        return (
            min(line.x1, line.x2),
            line.y1 - half,
            max(line.x1, line.x2),
            line.y1 + half,
        )
    return (
        line.x1 - half,
        min(line.y1, line.y2),
        line.x1 + half,
        max(line.y1, line.y2),
    )


def zone_box(zone: NoInkZone) -> tuple[float, float, float, float]:
    rect = zone.rect
    return (rect.x, rect.y, rect.x + rect.width, rect.y + rect.height)


def boxes_intersect(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    eps: float = MM_EPS,
) -> bool:
    """Closed-interval box overlap; touching counts as contact."""
    return not (
        a[2] < b[0] - eps
        or a[0] > b[2] + eps
        or a[3] < b[1] - eps
        or a[1] > b[3] + eps
    )


def overlap_box(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    return (
        max(a[0], b[0]),
        max(a[1], b[1]),
        min(a[2], b[2]),
        min(a[3], b[3]),
    )


def segment_stroke_hits_rect(
    x1: float, y1: float, x2: float, y2: float, width: float,
    rect: tuple[float, float, float, float] | Any,
) -> bool:
    """Low-level boundary check for an axis-aligned stroked segment.

    ``rect`` is either a ``(x, y, w, h)`` top-left rectangle (as
    :class:`folioimpose.imposition.Rect`) or a ``(min_x, min_y, max_x, max_y)``
    box. The stroke footprint is inflated by ``width / 2`` perpendicular
    to the segment, exactly as :func:`line_touches_zone` does.
    """
    if isinstance(rect, tuple) and len(rect) == 4 and not hasattr(rect, "x"):
        # Ambiguous 4-tuple: treat as (x, y, width, height) when the last
        # two look like extents relative to the first two; callers wanting
        # boxes use line/zone objects. Here accept Rect-like objects only
        # via the attribute path; tuples are interpreted as boxes.
        box = rect
    else:
        box = (rect.x, rect.y, rect.x + rect.width, rect.y + rect.height)
    orientation = HORIZONTAL if abs(y2 - y1) <= MM_EPS else VERTICAL
    fake = CutLine(
        id="ad-hoc", signature=0, sheet=0, side="front", panel="left", edge=TOP,
        physical_id="ad-hoc", orientation=orientation,
        x1=float(x1), y1=float(y1), x2=float(x2), y2=float(y2), width=float(width),
    )
    return boxes_intersect(line_box(fake), box)


def line_touches_zone(line: CutLine, zone: NoInkZone) -> bool:
    """True when the line's ink footprint touches/enters the no-ink zone."""
    return boxes_intersect(line_box(line), zone_box(zone))


# Descriptive aliases used across the desktop and release code.
cut_line_hits_zone = line_touches_zone
line_conflicts_with_zone = line_touches_zone
segment_touches_zone = line_touches_zone
stroke_reaches_zone = line_touches_zone


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def zones_for(stock: Any, spec: CuttingSpec | None = None) -> tuple[NoInkZone, ...]:
    """Build the device no-ink zones for a stock sheet."""
    spec = spec or CuttingSpec.default()
    if not spec.enabled:
        return ()
    # Imported lazily so this module stays free of imposition import cycles.
    from .imposition import Rect

    width, height = float(stock.width), float(stock.height)
    zones: list[NoInkZone] = []
    depth = float(spec.gripper_depth)
    edge = spec.gripper_edge
    if edge == TOP:
        rect = Rect(0.0, 0.0, width, depth)
    elif edge == BOTTOM:
        rect = Rect(0.0, height - depth, width, depth)
    elif edge == LEFT:
        rect = Rect(0.0, 0.0, depth, height)
    else:
        rect = Rect(width - depth, 0.0, depth, height)
    zones.append(NoInkZone(GRIPPER, GRIPPER, ZONE_LABELS[GRIPPER], rect, edge))

    guard = float(spec.fold_guard_width)
    if guard > 0:
        fold_x = width / 2.0
        zones.append(NoInkZone(
            FOLD_GUARD, FOLD_GUARD, ZONE_LABELS[FOLD_GUARD],
            Rect(fold_x - guard / 2.0, 0.0, guard, height),
            "fold",
        ))
    return tuple(zones)


def _line_id(signature_number: int, sheet_number: int, side: str, panel: str, edge: str) -> str:
    panel_code = "L" if panel == "left" else "R"
    return f"S{signature_number}-{sheet_number}-{side}-{panel_code}-{edge}"


def _physical_id(signature_number: int, sheet_number: int, panel: str, edge: str) -> str:
    panel_code = "L" if panel == "left" else "R"
    return f"edge-S{signature_number}-{sheet_number}-{panel_code}-{edge}"


def cut_lines_for_sheet(
    signature: Any, sheet: Any, spec: CuttingSpec | None = None,
) -> tuple[CutLine, ...]:
    """Generate the actual slitter lines from a sheet's finished trim rects."""
    spec = spec or CuttingSpec.default()
    lines: list[CutLine] = []
    sig_no = signature.number
    for side in SIDES:
        for placement in getattr(sheet, side):
            rect = placement.trim
            if rect is None:
                continue
            page = placement.slot.page
            x0, y0 = float(rect.x), float(rect.y)
            x1, y1 = x0 + float(rect.width), y0 + float(rect.height)
            panel = placement.panel
            base = dict(
                signature=sig_no, sheet=sheet.number, side=side, panel=panel,
                width=float(spec.line_width),
                logical_page=placement.slot.number if page is not None else None,
                revision=page.revision if page is not None else None,
            )
            lines.extend((
                CutLine(
                    id=_line_id(sig_no, sheet.number, side, panel, TOP),
                    edge=TOP, physical_id=_physical_id(sig_no, sheet.number, panel, TOP),
                    orientation=HORIZONTAL, x1=x0, y1=y0, x2=x1, y2=y0, **base,
                ),
                CutLine(
                    id=_line_id(sig_no, sheet.number, side, panel, BOTTOM),
                    edge=BOTTOM, physical_id=_physical_id(sig_no, sheet.number, panel, BOTTOM),
                    orientation=HORIZONTAL, x1=x0, y1=y1, x2=x1, y2=y1, **base,
                ),
                CutLine(
                    id=_line_id(sig_no, sheet.number, side, panel, LEFT),
                    edge=LEFT, physical_id=_physical_id(sig_no, sheet.number, panel, LEFT),
                    orientation=VERTICAL, x1=x0, y1=y0, x2=x0, y2=y1, **base,
                ),
                CutLine(
                    id=_line_id(sig_no, sheet.number, side, panel, RIGHT),
                    edge=RIGHT, physical_id=_physical_id(sig_no, sheet.number, panel, RIGHT),
                    orientation=VERTICAL, x1=x1, y1=y0, x2=x1, y2=y1, **base,
                ),
            ))
    return tuple(lines)


def build_cut_lines(signature: Any, spec: CuttingSpec | None = None) -> tuple[CutLine, ...]:
    """All cut lines for every sheet of a signature."""
    spec = spec or CuttingSpec.default()
    return tuple(
        line
        for sheet in signature.sheets
        for line in cut_lines_for_sheet(signature, sheet, spec)
    )


cut_lines_for_signature = build_cut_lines
generate_cut_lines = build_cut_lines
plan_cut_lines = build_cut_lines


def find_conflicts(
    lines: Iterable[CutLine], zones: Iterable[NoInkZone],
) -> tuple[CutConflict, ...]:
    conflicts: list[CutConflict] = []
    for line in lines:
        footprint = line_box(line)
        for zone in zones:
            zonebox = zone_box(zone)
            if boxes_intersect(footprint, zonebox):
                conflicts.append(CutConflict(line, zone, overlap_box(footprint, zonebox)))
    return tuple(conflicts)


def evaluate_signature(
    signature: Any, spec: CuttingSpec | dict[str, Any] | None = None,
) -> CuttingPlan:
    """Build zones + cut lines and run the shared no-ink conflict check."""
    cutting_spec = spec if isinstance(spec, CuttingSpec) else CuttingSpec.read(spec)
    zones = zones_for(signature.stock, cutting_spec)
    lines = build_cut_lines(signature, cutting_spec)
    conflicts = find_conflicts(lines, zones) if cutting_spec.enabled else ()
    return CuttingPlan(signature, cutting_spec, zones, lines, conflicts)


evaluate_cutting = evaluate_signature
check_cut_lines = evaluate_signature
analyze_cutting = evaluate_signature
cutting_plan = evaluate_signature


def cut_conflicts(
    signature: Any, spec: CuttingSpec | dict[str, Any] | None = None,
) -> tuple[CutConflict, ...]:
    return evaluate_signature(signature, spec).conflicts


def evaluate_job(job: Any) -> tuple[tuple[Any, CuttingPlan], ...]:
    """Evaluate every signature of a :class:`folioimpose.job.Job`."""
    spec = getattr(job, "press", None)
    return tuple((signature, evaluate_signature(signature, spec)) for signature in job.layout)
