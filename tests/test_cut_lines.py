"""Tests for slitter cut-line generation and no-ink-zone interception.

These pin the behaviour requested by the press workflow:

* cut lines are generated from the finished trim positions and shipped in
  both ``imposed.ps`` and ``manifest.json``;
* front and back instances of the same physical trim edge share an
  identity and matching geometry;
* the ink *stroke footprint* (centreline plus half the line width) is
  checked against the device gripper and protective fold edge, using one
  shared evaluator for the canvas and the release path;
* conflicts block signing and export without touching an existing
  package, and re-selecting paper clears the block so the new layout can
  be signed and exported;
* project files persist the cutting device settings.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from folioimpose.cutlines import (
    CuttingSpec,
    CutLine,
    NoInkZone,
    evaluate_signature,
    line_touches_zone,
    zones_for,
)
from folioimpose.imposition import Stock
from folioimpose.job import Job
from folioimpose.manuscript import Page
from folioimpose.output import export_job, postscript, preflight

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def sample_job():
    return Job.read(SAMPLES / "field-notes.json")


def make_page(page_id="p1", revision="r1", width=120, height=260, title="Boundary Map"):
    return Page(page_id, revision, title, ("edge test line",), width, height)


def boundary_job(spec=None, stock=None, page=None, capacity=4):
    spec = spec or CuttingSpec(line_width=2.0, gripper_depth=20.0,
                                gripper_edge="top", fold_guard_width=0.0)
    stock = stock or Stock("Grip Stock", 400, 301, 10, "long")
    return Job("Boundary Job", [page or make_page()], stock, capacity, press=spec)


class CutLinePlanning(unittest.TestCase):
    def test_sample_lines_come_from_trim_and_match_physical_edges(self):
        job = sample_job()
        plan1 = evaluate_signature(job.layout[0], job.press)

        line = plan1.line("S1-2-front-R-right")
        self.assertIsNotNone(line)
        self.assertEqual((line.x1, line.y1, line.x2, line.y2), (380.25, 50.5, 380.25, 250.5))
        self.assertEqual(line.orientation, "vertical")
        self.assertEqual(line.width, 0.5)
        self.assertEqual(line.physical_id, "edge-S1-2-R-right")

        counterpart = plan1.line("S1-2-back-R-right")
        self.assertIsNotNone(counterpart)
        self.assertEqual(counterpart.physical_id, line.physical_id)
        self.assertEqual((counterpart.x1, counterpart.y1, counterpart.x2, counterpart.y2),
                         (line.x1, line.y1, line.x2, line.y2))
        self.assertEqual([c.id for c in plan1.counterpart_lines(line)], ["S1-2-back-R-right"])

        # Every fully imposed signature-1 physical edge has front and back
        # instances with identical coordinates: the same physical cut edge.
        groups = plan1.physical_edges()
        self.assertEqual(len(groups), 16)
        for group in groups:
            self.assertTrue(group["front"], group)
            self.assertTrue(group["back"], group)
            self.assertEqual(len(group["front"]), 1)
            self.assertEqual(len(group["back"]), 1)
            front_geo = next(c for c in group["coordinates"] if c["side"] == "front")
            back_geo = next(c for c in group["coordinates"] if c["side"] == "back")
            self.assertEqual(front_geo["from"], back_geo["from"])
            self.assertEqual(front_geo["to"], back_geo["to"])

        # The bundled stock is clear of the default device zones.
        for signature in job.layout:
            plan = evaluate_signature(signature, job.press)
            self.assertEqual(plan.conflicts, ())
            self.assertEqual([z.id for z in plan.zones], ["gripper", "fold_guard"])

    def test_manifest_and_ps_ship_corresponding_cut_lines(self):
        job = sample_job()
        for number in (1, 2):
            job.sign(number, f"Proofreader {number}")
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(job, Path(folder) / "press.zip")
            with ZipFile(target) as archive:
                self.assertEqual(archive.namelist(), ["imposed.ps", "manifest.json"])
                ps = archive.read("imposed.ps").decode("ascii")
                manifest = json.loads(archive.read("manifest.json"))

        self.assertEqual(ps.count("%CutLinesBegin"), 8)
        self.assertIn("%CutLinesEnd S2-2-back", ps)
        self.assertIn("380.25 250.5 moveto 380.25 50.5 lineto stroke", ps)
        self.assertIn("0.5 setlinewidth", ps)
        self.assertIn("%%Pages: 8", ps)

        self.assertEqual(len(manifest["cut_lines"]), 44)
        self.assertEqual({z["id"] for z in manifest["no_ink_zones"]}, {"gripper", "fold_guard"})
        self.assertEqual(manifest["cut_conflicts"], [])
        shipped = next(line for line in manifest["cut_lines"] if line["id"] == "S1-2-front-R-right")
        self.assertEqual(shipped["edge_id"], "edge-S1-2-R-right")
        self.assertEqual(shipped["from"], {"x": 380.25, "y": 50.5})
        self.assertEqual(shipped["to"], {"x": 380.25, "y": 250.5})

        sheet2_front = manifest["signatures"][0]["sheets"][1]["front"]
        self.assertEqual(sheet2_front[1]["logical_page"], 3)
        side_lines = manifest["signatures"][0]["sheets"][1]["cut_lines"]["front"]
        self.assertEqual(len(side_lines), 8)
        self.assertTrue(all(line["id"].startswith("S1-2-front-") for line in side_lines))

    def test_renderer_emits_every_line_even_when_a_plan_conflicts(self):
        job = boundary_job()
        ps = postscript(job.layout, job.press).decode("ascii")
        # One sheet, two film sides: both page sections exist and the
        # conflicting line is still drawn (the export gate blocks release).
        self.assertEqual(ps.count("%CutLinesBegin"), 2)
        self.assertIn("% cutline id=S1-1-front-R-top", ps)
        # Top trim edge y=20.5 top-left -> PS bottom-left Y = 301-20.5 = 280.5.
        self.assertIn("235 280.5 moveto 355 280.5 lineto stroke", ps)


class StrokeWidthBoundary(unittest.TestCase):
    def test_center_just_inside_allowed_but_ink_edge_enters_gripper_blocks(self):
        job = boundary_job()
        plan = evaluate_signature(job.layout[0], job.press)
        self.assertEqual(len(plan.conflicts), 1)
        conflict = plan.conflicts[0]
        self.assertEqual(conflict.line.id, "S1-1-front-R-top")
        self.assertEqual(conflict.zone.id, "gripper")
        self.assertAlmostEqual(conflict.penetration_mm, 0.5, places=6)

        findings = preflight(job)
        cut = [f for f in findings if f.code == "cut-conflict"]
        self.assertEqual(len(cut), 1)
        self.assertEqual(cut[0].line_id, "S1-1-front-R-top")
        self.assertEqual(cut[0].zone_id, "gripper")
        self.assertIn("gripper", cut[0].message)

        with self.assertRaisesRegex(ValueError, "gripper"):
            job.sign(1, "Proofreader")

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "press.zip"
            target.write_bytes(b"previous package")
            with self.assertRaisesRegex(ValueError, "S1-1-front-R-top"):
                export_job(job, target)
            self.assertEqual(target.read_bytes(), b"previous package")

    def test_exact_boundary_and_half_width_predicate(self):
        stock = Stock("Test", 100, 100, 5, "long")
        zone = zones_for(stock, CuttingSpec(gripper_depth=10, fold_guard_width=0.0))[0]
        self.assertEqual(zone.id, "gripper")

        def horizontal(center_y, width, tag):
            return CutLine(tag, 1, 1, "front", "left", "top", f"edge-{tag}",
                           "horizontal", 10, center_y, 90, center_y, width)

        # Centre exactly on the zone boundary: closed contact blocks.
        self.assertTrue(line_touches_zone(horizontal(10.0, 1.0, "on-edge"), zone))
        # Centre 0.5 mm inside the allowed side with 1 mm width: the ink
        # edge lands exactly on the boundary -> touching blocks.
        self.assertTrue(line_touches_zone(horizontal(10.5, 1.0, "ink-at-edge"), zone))
        # Same centre, a hair wider: ink edge crosses 0.01 mm into the zone.
        self.assertTrue(line_touches_zone(horizontal(10.51, 1.02, "ink-inside"), zone))
        # Centre far enough in that the whole stroke clears the boundary.
        self.assertFalse(line_touches_zone(horizontal(10.51, 1.0, "clear"), zone))
        # A thin line whose centre is exactly on the boundary still touches.
        self.assertTrue(line_touches_zone(horizontal(10.0, 0.05, "thin-on-edge"), zone))

    def test_fold_guard_and_other_gripper_edges_are_enforced(self):
        # Right-panel inner trim edge at x=105 sits inside a 20 mm fold band
        # centred on x=100; the gripper band is zero depth to isolate it.
        spec = CuttingSpec(line_width=2.0, gripper_depth=0.0,
                           gripper_edge="top", fold_guard_width=20.0)
        stock = Stock("FoldStock", 200, 300, 10, "long")
        job = boundary_job(spec=spec, stock=stock, page=make_page(width=80, height=200))
        plan = evaluate_signature(job.layout[0], spec)
        self.assertTrue(plan.conflicts)
        self.assertTrue(all(c.zone.id == "fold_guard" for c in plan.conflicts))
        self.assertIn("S1-1-front-R-left", {c.line.id for c in plan.conflicts})
        with self.assertRaisesRegex(ValueError, "fold_guard"):
            job.sign(1, "Proofreader")

        bottom = zones_for(Stock("B", 425, 301, 12, "long"),
                           CuttingSpec(gripper_depth=12, gripper_edge="bottom",
                                       fold_guard_width=0))[0]
        self.assertEqual(bottom.rect.y, 289.0)
        clear_line = CutLine("clear", 1, 1, "front", "right", "bottom", "e",
                             "horizontal", 245.25, 250.5, 380.25, 250.5, 0.5)
        self.assertFalse(line_touches_zone(clear_line, bottom))

    def test_canvas_and_output_use_the_same_evaluator(self):
        # The desktop module must draw from the exact planner the release
        # path uses; the conflict ids therefore cannot diverge between the
        # canvas verdict and preflight/export.
        import folioimpose.desk as desk

        self.assertIs(desk.evaluate_signature, evaluate_signature)
        job = boundary_job()
        plan_ids = {c.line.id for c in evaluate_signature(job.layout[0], job.press).conflicts}
        finding_ids = {f.line_id for f in preflight(job) if f.code == "cut-conflict"}
        self.assertEqual(plan_ids, finding_ids)


class RecoveryAndPersistence(unittest.TestCase):
    def test_reselect_paper_clears_block_and_allows_sign_and_export(self):
        job = boundary_job()
        self.assertTrue(evaluate_signature(job.layout[0], job.press).conflicts)

        # Recovery path: choose taller stock so the top trim edge moves to
        # y=30 mm; the 2 mm stroke (edge at 29) clears the 20 mm gripper.
        job.configure(Stock("Tall Stock", 400, 320, 10, "long"), 4)
        plan = evaluate_signature(job.layout[0], job.press)
        self.assertEqual(plan.conflicts, ())
        self.assertEqual([f.code for f in preflight(job) if f.code == "cut-conflict"], [])

        approval = job.sign(1, "Proofreader")
        self.assertEqual(approval.signer, "Proofreader")
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(job, Path(folder) / "press.zip")
            with ZipFile(target) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                ps = archive.read("imposed.ps").decode("ascii")
        self.assertEqual(manifest["cut_conflicts"], [])
        self.assertTrue(manifest["cut_lines"])
        self.assertIn("%CutLinesBegin", ps)

    def test_changing_device_limits_can_resolve_without_new_paper(self):
        job = boundary_job()
        self.assertTrue(evaluate_signature(job.layout[0], job.press).conflicts)
        job.set_press(CuttingSpec(line_width=0.5, gripper_depth=20.0,
                                  gripper_edge="top", fold_guard_width=0.0))
        self.assertEqual(evaluate_signature(job.layout[0], job.press).conflicts, ())
        job.sign(1, "Proofreader")  # must not raise

    def test_press_settings_persist_in_project_and_legacy_project_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "press-project.json"
            data = json.loads((SAMPLES / "field-notes.json").read_text(encoding="utf-8"))
            data["press"] = {
                "line_width": 1.25, "gripper_depth": 7,
                "gripper_edge": "bottom", "fold_guard_width": 4,
            }
            project.write_text(json.dumps(data), encoding="utf-8")
            job = Job.read(project)
            self.assertEqual(job.press.line_width, 1.25)
            self.assertEqual(job.press.gripper_depth, 7.0)
            self.assertEqual(job.press.gripper_edge, "bottom")
            self.assertEqual(job.press.fold_guard_width, 4.0)

            saved = Path(folder) / "saved.json"
            job.save(saved)
            self.assertEqual(Job.read(saved).record(), job.record())

            legacy = Job.read(SAMPLES / "field-notes.json")
            self.assertEqual(legacy.press, CuttingSpec())
            legacy_path = Path(folder) / "legacy-saved.json"
            legacy.save(legacy_path)
            self.assertEqual(Job.read(legacy_path).record(), legacy.record())

    def test_device_settings_embedded_in_stock_record_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "stock-device.json"
            data = json.loads((SAMPLES / "field-notes.json").read_text(encoding="utf-8"))
            data["stock"]["gripper_depth"] = 18
            data["stock"]["line_width"] = 3.0
            project.write_text(json.dumps(data), encoding="utf-8")
            job = Job.read(project)
            self.assertEqual(job.press.gripper_depth, 18.0)
            self.assertEqual(job.press.line_width, 3.0)

    def test_invalid_press_settings_are_rejected(self):
        with self.assertRaises(ValueError):
            CuttingSpec.read({"line_width": -1})
        with self.assertRaises(ValueError):
            CuttingSpec.read({"gripper_edge": "north"})
        with self.assertRaises(ValueError):
            CuttingSpec.read({"gripper_depth": "too deep"})


@unittest.skipUnless(os.environ.get("DISPLAY"), "Tk canvas parity test requires a display")
class CanvasParity(unittest.TestCase):
    """Real Tk canvas check: the drawn verdict matches preflight."""

    def test_canvas_tags_mark_conflict_line_and_zones(self):
        import tkinter as tk
        from folioimpose.desk import Workbench

        root = tk.Tk()
        root.withdraw()
        try:
            job = boundary_job()
            wb = Workbench(root, "/tmp/boundary.json", job)
            root.update_idletasks()
            root.update()
            wb.signature.set(1)
            wb.sheet.set(1)
            wb.mode.set("Front")
            wb.draw()
            root.update_idletasks()

            conflict_items = [
                item for item in wb.canvas.find_all()
                if "conflict-line" in wb.canvas.gettags(item)
            ]
            self.assertEqual(len(conflict_items), 1)
            zone_items = [
                item for item in wb.canvas.find_all()
                if any(tag.startswith("zone:") for tag in wb.canvas.gettags(item))
            ]
            self.assertTrue(zone_items)
            self.assertIn("BLOCKED", wb.status.get())
            # The same finding the release gate reports is the canvas conflict.
            self.assertEqual(
                {f.line_id for f in preflight(job) if f.code == "cut-conflict"},
                {"S1-1-front-R-top"},
            )
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
