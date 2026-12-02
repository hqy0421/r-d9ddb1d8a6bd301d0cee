import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from folioimpose.imposition import Stock
from folioimpose.job import Job
from folioimpose.manuscript import Page
from folioimpose.output import export_job, preflight
from folioimpose.proofs import fingerprint

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def page_material(name):
    return Page.read(json.loads((SAMPLES / name).read_text(encoding="utf-8")))


def sheet_pages(sheet, side):
    return tuple(p.slot.number if p.slot.page else None for p in getattr(sheet, side))


class PressWorkflow(unittest.TestCase):
    def setUp(self):
        self.job = Job.read(SAMPLES / "field-notes.json")

    def sign_all(self):
        return [self.job.sign(n, f"Proofreader {n}") for n in (1, 2)]

    def test_booklet_side_assignments_and_tail_padding(self):
        outer, inner = self.job.layout[0].sheets
        expected = ((8, 1), (2, 7), (6, 3), (4, 5))
        actual = tuple(sheet_pages(sheet, side) for sheet in (outer, inner) for side in ("front", "back"))
        self.assertEqual(actual, expected)
        tail_outer, tail_inner = self.job.layout[1].sheets
        self.assertEqual(sheet_pages(tail_outer, "front"), (None, 9))
        self.assertEqual(sheet_pages(tail_outer, "back"), (10, None))
        self.assertEqual(sheet_pages(tail_inner, "front"), (None, 11))
        self.assertEqual(sheet_pages(tail_inner, "back"), (None, None))
        self.assertEqual([s.binding for s in self.job.layout[1].slots], list(range(1, 9)))

    def test_alternate_device_turn_rotates_only_back_side(self):
        self.sign_all()
        self.job.configure(Stock("Mill B", 425, 301, 12, "short"), 8)
        outer = self.job.layout[0].sheets[0]
        self.assertEqual(sheet_pages(outer, "front"), (8, 1))
        self.assertEqual(sheet_pages(outer, "back"), (7, 2))
        self.assertEqual([p.rotation for p in (*outer.front, *outer.back)], [0, 0, 180, 180])
        self.assertEqual(len(preflight(self.job)), 2)

    def test_substitution_preserves_placement_and_requires_fresh_signature(self):
        prior = self.sign_all()
        replacement = page_material("tide-window-r2.json")
        original = self.job.pages[2]
        self.job.replace_page("p03", replacement)
        inner_right = self.job.layout[0].sheets[1].front[1]
        self.assertEqual((inner_right.slot.number, inner_right.slot.page), (3, replacement))
        self.assertIsNone(self.job.approval_for(self.job.layout[0]))
        self.assertEqual(self.job.approval_for(self.job.layout[1]), prior[1])
        self.assertEqual(prior[0].signature.slots[2].page, original)
        self.job.replace_page("p03", original)
        self.assertEqual(fingerprint(self.job.layout[0]), prior[0].digest)
        self.assertIsNone(self.job.approval_for(self.job.layout[0]))
        self.assertEqual([finding.signature for finding in preflight(self.job)], [1])

    def test_oversize_page_blocks_sign_and_export_without_overwriting(self):
        self.sign_all()
        self.job.replace_page("p03", page_material("wide-tide-map-r3.json"))
        self.assertTrue(any("Sheet 2 front right" in issue.message for issue in preflight(self.job)))
        with self.assertRaisesRegex(ValueError, "trim"):
            self.job.sign(1, "Proofreader")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "press.zip"
            target.write_bytes(b"previous package")
            with self.assertRaisesRegex(ValueError, "page 3"):
                export_job(self.job, target)
            self.assertEqual(target.read_bytes(), b"previous package")

    def test_release_contains_signed_sides_with_artwork_and_dimensions(self):
        self.sign_all()
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(self.job, Path(folder) / "press.zip")
            with ZipFile(target) as archive:
                self.assertEqual(archive.namelist(), ["imposed.ps", "manifest.json"])
                layout = json.loads(archive.read("manifest.json"))
                ps = archive.read("imposed.ps").decode("ascii")
        rows = layout["signatures"]
        self.assertEqual([s["signed_by"] for s in rows], ["Proofreader 1", "Proofreader 2"])
        page = rows[0]["sheets"][1]["front"][1]
        self.assertEqual(page["trim"], {"x": 245.25, "y": 50.5, "width": 135, "height": 200})
        self.assertIn("%%Pages: 8", ps)
        self.assertIn("%%Page: S1-2-front 3\n", ps)
        self.assertIn("245.25 50.5 translate", ps)
        self.assertIn("(Tide Window) show", ps)

    def test_existing_v1_history_has_active_and_superseded_proofs(self):
        job = Job.read(SAMPLES / "field-notes-v1-proof-history.json")
        self.assertEqual(job.pages[2].revision, "r2")
        self.assertEqual(job.history[0].signature.slots[2].page.revision, "r1")
        self.assertIsNone(job.approval_for(job.layout[0]))
        self.assertEqual(job.approval_for(job.layout[1]).signer, "Ivo Proof")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "saved.json"
            job.save(target)
            self.assertEqual(Job.read(target).record(), job.record())
