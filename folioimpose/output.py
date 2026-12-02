"""Preflight and deterministic two-sided PostScript production packages."""

from dataclasses import asdict, dataclass
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .cutlines import (
    CuttingSpec,
    CuttingPlan,
    CutLine,
    CutConflict,
    NoInkZone,
    CuttingPlan as CutPlan,
    evaluate_signature,
    build_cut_lines,
    zones_for,
    line_touches_zone,
    find_conflicts,
)
from .imposition import placement_record, trim_fits
from .job import atomic_write
from .proofs import fingerprint


@dataclass(frozen=True)
class Finding:
    signature: int
    message: str
    code: str = "needs-signature"
    sheet: int | None = None
    side: str | None = None
    panel: str | None = None
    line_id: str | None = None
    zone_id: str | None = None


def preflight(job):
    issues = []
    for signature in job.layout:
        if job.approval_for(signature) is None:
            issues.append(Finding(signature.number, "Current layout needs a signed proof"))
        for sheet in signature.sheets:
            for side in ("front", "back"):
                for placement in getattr(sheet, side):
                    if not trim_fits(placement, signature.stock):
                        page = placement.slot.number
                        issues.append(Finding(
                            signature.number,
                            f"Sheet {sheet.number} {side} {placement.panel}: page {page} trim exceeds the printable panel",
                            code="trim", sheet=sheet.number, side=side, panel=placement.panel,
                        ))
        plan = evaluate_signature(signature, getattr(job, "press", None))
        for conflict in plan.conflicts:
            line, zone = conflict.line, conflict.zone
            issues.append(Finding(
                signature.number, conflict.message, code="cut-conflict",
                sheet=line.sheet, side=line.side, panel=line.panel,
                line_id=line.id, zone_id=zone.id,
            ))
        for sheet in signature.sheets:
            for side in ("front", "back"):
                has_trim = any(placement.trim is not None for placement in getattr(sheet, side))
                if has_trim and not plan.lines_for(sheet.number, side):
                    issues.append(Finding(
                        signature.number,
                        f"Sheet {sheet.number} {side}: no slitter cut lines were generated for "
                        f"a trimmed side; refusing to release a sheet missing cut lines",
                        code="cut-missing", sheet=sheet.number, side=side,
                    ))
    return tuple(issues)


def ps_string(value):
    escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"({escaped})"


def render_panel(placement, sheet_height):
    rect = placement.trim
    if rect is None:
        return []
    page = placement.slot.page
    bottom = sheet_height - rect.y - rect.height
    w, h = rect.width, rect.height
    inset = min(w, h) * 0.08
    return [
        "gsave", f"{rect.x:g} {bottom:g} translate",
        *([f"{w:g} {h:g} translate 180 rotate"] if placement.rotation else []),
        f"0 0 {w} {h} rectclip",
        "0.96 setgray", f"0 0 {w} {h} rectfill",
        "0.22 0.38 0.32 setrgbcolor", f"0 {h * 0.82:g} {w} {h * 0.18:g} rectfill",
        "1 setgray", f"/Helvetica-Bold findfont {min(w, h) * 0.065:g} scalefont setfont",
        f"{inset:g} {h * 0.89:g} moveto {ps_string(page.title)} show",
        "0 setgray", f"/Helvetica findfont {min(w, h) * 0.041:g} scalefont setfont",
        *[f"{inset:g} {h * (0.73 - idx * 0.063):g} moveto {ps_string(line)} show"
          for idx, line in enumerate(page.lines)],
        f"{inset:g} {inset:g} moveto {ps_string(str(placement.slot.number))} show",
        "grestore",
        f"0 setgray 0.18 setlinewidth {rect.x:g} {bottom:g} {w} {h} rectstroke",
    ]


def render_cut_lines(plan, sheet_number, side, sheet_height):
    """Emit the slitter cut lines for one PS page in millimetre user units.

    Coordinates are converted from top-left millimetres to the PostScript
    bottom-left origin exactly like :func:`render_panel`. Every planned
    line is emitted, so a released page can never silently miss a cut.
    """
    lines = [f"%CutLinesBegin S{plan.signature.number}-{sheet_number}-{side}"]
    for line in plan.lines_for(sheet_number, side):
        y1_ps = sheet_height - line.y1
        y2_ps = sheet_height - line.y2
        lines.extend([
            f"% cutline id={line.id} physical_edge={line.physical_id} "
            f"orientation={line.orientation} width_mm={line.width:g}",
            "0 setgray",
            f"{line.width:g} setlinewidth",
            f"{line.x1:g} {y1_ps:g} moveto {line.x2:g} {y2_ps:g} lineto stroke",
        ])
    lines.append(f"%CutLinesEnd S{plan.signature.number}-{sheet_number}-{side}")
    return lines


def postscript(layout, press=None):
    spec = press if isinstance(press, CuttingSpec) else CuttingSpec.read(press)
    sheet_count = sum(len(signature.sheets) for signature in layout)
    lines = ["%!PS-Adobe-3.0", "%%Creator: FolioImpose", f"%%Pages: {sheet_count * 2}", "%%EndComments"]
    ordinal = 0
    for signature in layout:
        stock = signature.stock
        plan = evaluate_signature(signature, spec)
        for sheet in signature.sheets:
            for side in ("front", "back"):
                ordinal += 1
                points = 72 / 25.4
                lines.extend([
                    f"%%Page: S{signature.number}-{sheet.number}-{side} {ordinal}",
                    f"<< /PageSize [{stock.width * points:.6f} {stock.height * points:.6f}] >> setpagedevice",
                    "gsave", f"{points:.12f} dup scale",
                ])
                for placement in getattr(sheet, side):
                    lines.extend(render_panel(placement, stock.height))
                lines.extend(render_cut_lines(plan, sheet.number, side, stock.height))
                lines.extend(["grestore", "showpage"])
    return ("\n".join([*lines, "%%EOF"]) + "\n").encode("ascii")


def line_manifest_record(line):
    return line.record()


def conflict_manifest_record(conflict):
    return {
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


def manifest(job):
    press = getattr(job, "press", CuttingSpec.default())
    signatures = []
    all_cut_lines = []
    all_zones = []
    all_conflicts = []
    cutting_plans = []
    for signature in job.layout:
        approval = job.approval_for(signature)
        plan = evaluate_signature(signature, press)
        all_cut_lines.extend(line.record() for line in plan.lines)
        for zone in plan.zones:
            if zone.id not in {item["id"] for item in all_zones}:
                all_zones.append(zone.record())
        all_conflicts.extend(conflict_manifest_record(item) for item in plan.conflicts)
        cutting_plans.append(plan.record())
        sheet_records = []
        for sheet in signature.sheets:
            sheet_record = {
                "number": sheet.number,
                **{side: [placement_record(p) for p in getattr(sheet, side)] for side in ("front", "back")},
                "cut_lines": {
                    side: [line.record() for line in plan.lines_for(sheet.number, side)]
                    for side in ("front", "back")
                },
            }
            sheet_records.append(sheet_record)
        signatures.append({
            "number": signature.number, "first_logical_page": signature.first,
            "stock": asdict(signature.stock),
            "layout_sha256": fingerprint(signature), "signed_by": approval.signer,
            "sheets": sheet_records,
        })
    return {
        "format": 1, "job": job.name, "coordinates": "top-left millimetres",
        "press": press.record(),
        "cut_lines": all_cut_lines,
        "no_ink_zones": all_zones,
        "cut_conflicts": all_conflicts,
        "cutting": {"coordinates": "top-left millimetres", "plans": cutting_plans},
        "signatures": signatures,
    }


def export_job(job, target):
    findings = preflight(job)
    if findings:
        raise ValueError("\n".join(f"Signature {item.signature}: {item.message}" for item in findings))
    target = Path(target)
    package = io.BytesIO()
    with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in (
            ("imposed.ps", postscript(job.layout, getattr(job, "press", None))),
            ("manifest.json", json.dumps(manifest(job), ensure_ascii=False, indent=2).encode("utf-8") + b"\n"),
        ):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    atomic_write(target, package.getvalue())
    return target
