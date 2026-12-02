"""Project state, current proofs and V1 workbench persistence."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import tempfile

from .imposition import Stock, plan, trim_fits
from .manuscript import identifier, read_pages, substitute
from .proofs import Approval, current_approval, fingerprint
from .cutlines import CuttingSpec, evaluate_signature


def atomic_write(path, payload):
    path = Path(path)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


class Job:
    def __init__(self, name, pages, stock, capacity, history=(), active=(), press=None,
                 device=None, cutting=None):
        self.name = identifier(name, "job name")
        self.pages, self.stock, self.capacity = pages, stock, capacity
        self.layout = plan(pages, stock, capacity)
        self.history = tuple(history)
        self.active = frozenset(active)
        press_record = press if press is not None else (device if device is not None else cutting)
        self.press = press_record if isinstance(press_record, CuttingSpec) else CuttingSpec.read(press_record)
        evidence = {approval.digest for approval in self.history}
        available = {fingerprint(signature) for signature in self.layout}
        if not self.active <= evidence & available:
            raise ValueError("Active approvals must match the current layout and its history")

    @classmethod
    def read(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if type(data["format"]) is not int or data["format"] != 1:
            raise ValueError("Unsupported FolioImpose project format")
        press_record = None
        for key in ("press", "cutting", "device", "cut_line_config", "cutlines"):
            if data.get(key) is not None:
                press_record = data[key]
                break
        if press_record is None:
            stock_record = data["stock"]
            if isinstance(stock_record, dict) and any(
                key in stock_record for key in (
                    "line_width", "stroke_width", "gripper_depth", "gripper_width",
                    "gripper_edge", "fold_guard_width", "fold_guard", "spine_guard",
                    "gripper",
                )
            ):
                press_record = stock_record
        return cls(
            data["name"], read_pages(data["pages"]), Stock.read(data["stock"]),
            data["capacity"], (Approval.read(item) for item in data["history"]), data["active"],
            press=press_record,
        )

    def record(self):
        return {
            "format": 1, "name": self.name, "pages": [page.record() for page in self.pages],
            "stock": asdict(self.stock), "capacity": self.capacity,
            "press": self.press.record(),
            "history": [approval.record() for approval in self.history], "active": sorted(self.active),
        }

    def save(self, path):
        atomic_write(path, (json.dumps(self.record(), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def replan(self, pages, stock, capacity):
        layout = plan(pages, stock, capacity)
        active = self.active & {fingerprint(signature) for signature in layout}
        self.pages, self.stock, self.capacity, self.layout, self.active = pages, stock, capacity, layout, active

    def replace_page(self, target, replacement):
        self.replan(substitute(self.pages, target, replacement), self.stock, self.capacity)

    def configure(self, stock, capacity, press=None):
        self.replan(self.pages, stock, capacity)
        if press is not None:
            self.set_press(press)

    def set_press(self, press):
        self.press = press if isinstance(press, CuttingSpec) else CuttingSpec.read(press)

    def sign(self, number, signer):
        if not 1 <= number <= len(self.layout):
            raise ValueError("Unknown signature number")
        signature = self.layout[number - 1]
        if any(not trim_fits(p, signature.stock) for sheet in signature.sheets for p in (*sheet.front, *sheet.back)):
            raise ValueError("Resolve trim violations before signing")
        plan = evaluate_signature(signature, self.press)
        if plan.conflicts:
            raise ValueError(plan.conflicts[0].message)
        approval = Approval.sign(signature, signer)
        self.history += (approval,)
        self.active |= {approval.digest}
        return approval

    def approval_for(self, signature):
        if fingerprint(signature) in self.active:
            return current_approval(signature, self.history)
        return None
