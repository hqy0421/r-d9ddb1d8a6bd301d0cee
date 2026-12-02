"""Preflight and deterministic two-sided PostScript production packages."""

from dataclasses import asdict, dataclass
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .imposition import placement_record, trim_fits
from .job import atomic_write
from .proofs import fingerprint


@dataclass(frozen=True)
class Finding:
    signature: int
    message: str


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
                        issues.append(Finding(signature.number, f"Sheet {sheet.number} {side} {placement.panel}: page {page} trim exceeds the printable panel"))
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


def postscript(layout):
    sheet_count = sum(len(signature.sheets) for signature in layout)
    lines = ["%!PS-Adobe-3.0", "%%Creator: FolioImpose", f"%%Pages: {sheet_count * 2}", "%%EndComments"]
    ordinal = 0
    for signature in layout:
        stock = signature.stock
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
                lines.extend(["grestore", "showpage"])
    return ("\n".join([*lines, "%%EOF"]) + "\n").encode("ascii")


def manifest(job):
    signatures = []
    for signature in job.layout:
        approval = job.approval_for(signature)
        signatures.append({
            "number": signature.number, "first_logical_page": signature.first,
            "stock": asdict(signature.stock),
            "layout_sha256": fingerprint(signature), "signed_by": approval.signer,
            "sheets": [
                {
                    "number": sheet.number,
                    **{side: [placement_record(p) for p in getattr(sheet, side)] for side in ("front", "back")},
                }
                for sheet in signature.sheets
            ],
        })
    return {"format": 1, "job": job.name, "coordinates": "top-left millimetres", "signatures": signatures}


def export_job(job, target):
    findings = preflight(job)
    if findings:
        raise ValueError("\n".join(f"Signature {item.signature}: {item.message}" for item in findings))
    target = Path(target)
    package = io.BytesIO()
    with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in (
            ("imposed.ps", postscript(job.layout)),
            ("manifest.json", json.dumps(manifest(job), ensure_ascii=False, indent=2).encode("utf-8") + b"\n"),
        ):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    atomic_write(target, package.getvalue())
    return target
