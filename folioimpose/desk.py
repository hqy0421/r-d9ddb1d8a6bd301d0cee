"""Tk workbench for reviewing, signing and releasing imposed signatures."""

import argparse
import json
import sys
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .imposition import Stock, trim_fits
from .job import Job
from .manuscript import Page
from .output import export_job, preflight
from .cutlines import CuttingSpec, evaluate_signature

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
INK = "#23352d"
PAPER = "#fffdf7"
WASH = "#e6eee7"
BAND = "#355c4d"
CUT_LINE = "#1f5f8b"
CUT_CONFLICT = "#c0392b"
ZONE_GRIPPER_FILL = "#f2c6b4"
ZONE_FOLD_FILL = "#f3dfae"
ZONE_GRIPPER_EDGE = "#a33a24"
ZONE_FOLD_EDGE = "#9a6b12"
FOCUS = "#7b1fa2"


class Workbench:
    def __init__(self, root, path, job):
        self.root, self.path, self.job = root, path, job
        self.archived = None
        self.dirty = False
        self.signature = tk.IntVar(value=1)
        self.sheet = tk.IntVar(value=1)
        self.mode = tk.StringVar(value="Front")
        self.status = tk.StringVar()
        self.caption = tk.StringVar()
        self.focus_line = None
        self.focus_zone = None
        self.issues = ()
        self.current_plan = None

        root.geometry("1110x720")
        root.minsize(870, 500)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.configure("Title.TLabel", font=("TkDefaultFont", 17, "bold"))

        commands = ttk.Frame(root, padding=(12, 10))
        commands.pack(fill="x")
        for title, command in (
            ("Open project", self.open_project), ("Save as", self.save),
            ("Paper & fold", self.configure), ("Sign signature", self.sign),
            ("Proof history", self.show_history), ("Preflight", self.inspect),
            ("Export press package", self.export),
        ):
            ttk.Button(commands, text=title, command=lambda action=command: self.run(action)).pack(side="left", padx=(0, 4))

        body = ttk.Panedwindow(root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=12)
        rail, workspace = ttk.Frame(body, padding=(0, 8, 8, 8)), ttk.Frame(body, padding=(8, 8, 0, 8))
        body.add(rail, weight=0)
        body.add(workspace, weight=1)

        ttk.Label(rail, text="Approved manuscript", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        listing = ttk.Frame(rail)
        listing.pack(fill="both", expand=True)
        self.pages = ttk.Treeview(listing, columns=("position", "title", "revision"), show="headings", selectmode="browse")
        for column, label, width in (("position", "Page", 52), ("title", "Artwork", 188), ("revision", "Rev", 54)):
            self.pages.heading(column, text=label)
            self.pages.column(column, width=width, minwidth=40, stretch=column == "title")
        page_scroll = ttk.Scrollbar(listing, orient="vertical", command=self.pages.yview)
        self.pages.configure(yscrollcommand=page_scroll.set)
        self.pages.pack(side="left", fill="both", expand=True)
        page_scroll.pack(side="right", fill="y")
        self.pages.bind("<<TreeviewSelect>>", self.page_selected)
        ttk.Button(rail, text="Replace selected page", command=lambda: self.run(self.replace)).pack(fill="x", pady=(8, 0))

        ttk.Label(workspace, textvariable=self.caption, style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        selectors = ttk.Frame(workspace)
        selectors.pack(fill="x")
        ttk.Label(selectors, text="Signature").pack(side="left")
        self.signature_box = ttk.Combobox(selectors, textvariable=self.signature, width=4, state="readonly")
        self.signature_box.pack(side="left", padx=(4, 12))
        self.signature_box.bind("<<ComboboxSelected>>", self.select_signature)
        ttk.Label(selectors, text="Sheet").pack(side="left")
        self.sheet_box = ttk.Combobox(selectors, textvariable=self.sheet, width=4, state="readonly")
        self.sheet_box.pack(side="left", padx=(4, 12))
        self.sheet_box.bind("<<ComboboxSelected>>", self.draw)
        for mode in ("Front", "Back", "Folded"):
            ttk.Radiobutton(selectors, text=mode, variable=self.mode, value=mode, command=self.draw).pack(side="left")
        ttk.Button(selectors, text="Current layout", command=self.show_current).pack(side="right")

        self.canvas = tk.Canvas(workspace, background=WASH, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=(10, 0))
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.tag_bind("cutline", "<Button-1>", self.on_canvas_pick)
        self.canvas.tag_bind("noink-zone", "<Button-1>", self.on_canvas_pick)
        ttk.Label(root, textvariable=self.status, padding=(12, 8)).pack(fill="x")
        self.refresh()

    def run(self, action):
        try:
            action()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror("FolioImpose", str(exc), parent=self.root)

    def confirm_discard(self):
        return not self.dirty or messagebox.askyesno(
            "Unsaved project", "Discard unsaved project changes?", parent=self.root
        )

    def close(self):
        if self.confirm_discard():
            self.root.destroy()

    def open_project(self):
        if not self.confirm_discard():
            return
        selected = filedialog.askopenfilename(parent=self.root, filetypes=[("FolioImpose project", "*.json")])
        if selected:
            job = Job.read(selected)
            self.job, self.path = job, Path(selected)
            self.archived, self.dirty = None, False
            self.focus_line = self.focus_zone = None
            self.issues = ()
            self.pages.selection_remove(*self.pages.selection())
            self.signature.set(1)
            self.sheet.set(1)
            self.refresh()

    def save(self):
        selected = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".json", initialfile=self.path.name,
            filetypes=[("FolioImpose project", "*.json")],
        )
        if selected:
            self.job.save(selected)
            self.path, self.dirty = Path(selected), False
            self.refresh()

    def require_current(self):
        if self.archived is not None:
            raise ValueError("Switch to Current layout to change or export the project")

    def replace(self):
        self.require_current()
        selected = self.pages.selection()
        if not selected:
            raise ValueError("Select a logical page first")
        path = filedialog.askopenfilename(
            parent=self.root, initialdir=SAMPLES, filetypes=[("Approved page", "*.json")]
        )
        if path:
            page = Page.read(json.loads(Path(path).read_text(encoding="utf-8-sig")))
            self.job.replace_page(selected[0], page)
            self.dirty = True
            self.refresh()
            self.pages.selection_set(page.id)

    def configure(self):
        self.require_current()
        dialog = tk.Toplevel(self.root)
        dialog.title("Paper and fold")
        dialog.transient(self.root)
        dialog.grab_set()
        values = {}
        fields = (
            ("name", "Stock name", self.job.stock.name, "entry"),
            ("width", "Width (mm)", self.job.stock.width, "int"),
            ("height", "Height (mm)", self.job.stock.height, "int"),
            ("margin", "Edge allowance (mm)", self.job.stock.margin, "int"),
            ("turn", "Turnover", self.job.stock.turn, "turn"),
            ("capacity", "Pages per signature", self.job.capacity, "capacity"),
            ("line_width", "Cut line width (mm, ink stroke)", self.job.press.line_width, "float"),
            ("gripper_depth", "Gripper no-ink depth (mm)", self.job.press.gripper_depth, "float"),
            ("gripper_edge", "Gripper edge", self.job.press.gripper_edge, "gripper_edge"),
            ("fold_guard_width", "Fold guard width (mm, total)", self.job.press.fold_guard_width, "float"),
        )
        for i, (field, label, value, kind) in enumerate(fields):
            ttk.Label(dialog, text=label, padding=(12, 6)).grid(row=i, column=0, sticky="w")
            values[field] = tk.StringVar(value=value)
            if kind == "turn":
                widget = ttk.Combobox(dialog, textvariable=values[field], values=("long", "short"), state="readonly")
            elif kind == "capacity":
                widget = ttk.Combobox(dialog, textvariable=values[field], values=(4, 8, 12, 16), state="readonly")
            elif kind == "gripper_edge":
                widget = ttk.Combobox(
                    dialog, textvariable=values[field],
                    values=("top", "bottom", "left", "right"), state="readonly",
                )
            else:
                widget = ttk.Entry(dialog, textvariable=values[field])
            widget.grid(row=i, column=1, padx=(0, 12), sticky="ew")

        def apply():
            try:
                stock = Stock.read({
                    "name": values["name"].get(),
                    "width": int(values["width"].get()),
                    "height": int(values["height"].get()),
                    "margin": int(values["margin"].get()),
                    "turn": values["turn"].get(),
                })
                press = CuttingSpec.read({
                    "line_width": float(values["line_width"].get()),
                    "gripper_depth": float(values["gripper_depth"].get()),
                    "gripper_edge": values["gripper_edge"].get(),
                    "fold_guard_width": float(values["fold_guard_width"].get()),
                })
                self.job.configure(stock, int(values["capacity"].get()), press=press)
            except ValueError as exc:
                messagebox.showerror("Paper and fold", str(exc), parent=dialog)
                return
            self.dirty = True
            self.focus_line = self.focus_zone = None
            dialog.destroy()
            self.refresh()

        ttk.Button(dialog, text="Reimpose", command=apply).grid(row=len(fields), column=1, padx=12, pady=12, sticky="e")
        ttk.Label(
            dialog,
            text="Cut lines whose ink stroke touches the gripper or fold guard block signing and export; "
                 "choose different paper or limits, then sign the new layout.",
            wraplength=420, justify="left", padding=(12, 0, 12, 12), foreground="#7a3b2e",
        ).grid(row=len(fields) + 1, column=0, columnspan=2, sticky="w")
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def sign(self):
        self.require_current()
        signer = simpledialog.askstring("Sign proof", "Proofreader name", parent=self.root)
        if signer is not None:
            self.job.sign(self.signature.get(), signer.strip())
            self.dirty = True
            self.refresh()

    def show_history(self):
        if not self.job.history:
            messagebox.showinfo("Proof history", "This project has no signed proofs.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Proof history")
        dialog.transient(self.root)
        rows = tk.Listbox(dialog, width=72, height=min(len(self.job.history), 12), exportselection=False)
        rows.pack(fill="both", expand=True, padx=12, pady=12)
        history = tuple(reversed(self.job.history))
        for approval in history:
            layout = approval.signature
            rows.insert("end", f"Signature {layout.number}  |  {approval.signer}  |  {layout.stock.name}  |  {approval.digest[:12]}")
        rows.selection_set(0)

        def choose(_=None):
            selected = rows.curselection()
            if selected:
                self.archived = history[selected[0]]
                self.signature.set(self.archived.signature.number)
                self.sheet.set(1)
                dialog.destroy()
                self.refresh()

        rows.bind("<Double-Button-1>", choose)
        rows.bind("<Return>", choose)
        ttk.Button(dialog, text="Review selected proof", command=choose).pack(anchor="e", padx=12, pady=(0, 12))

    def show_current(self):
        self.archived = None
        self.refresh()

    def inspect(self, focus_line=None, focus_zone=None):
        self.require_current()
        issues = preflight(self.job)
        self.issues = issues
        if not issues:
            messagebox.showinfo("Preflight", "All signatures are signed, fit the stock and "
                                            "every cut line clears the device no-ink zones.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Preflight findings")
        dialog.transient(self.root)
        rows = tk.Listbox(dialog, width=110, height=min(16, len(issues)), exportselection=False)
        rows.pack(fill="both", expand=True, padx=12, pady=(12, 4))
        for issue in issues:
            tag = {"cut-conflict": "[CUT BLOCK] ", "trim": "[TRIM] ", "needs-signature": "[SIGN] "}.get(issue.code, "")
            rows.insert("end", f"Signature {issue.signature}  |  {tag}{issue.message}")

        def focus(_):
            selection = rows.curselection()
            if selection:
                self.focus_issue(issues[selection[0]])
                dialog.destroy()

        rows.bind("<Double-Button-1>", focus)
        rows.bind("<Return>", focus)
        ttk.Label(
            dialog,
            text="Double-click an objection to locate its sheet, the device no-ink zone and the conflicting cut line on the canvas.",
            padding=(12, 0, 12, 8), foreground="#555",
        ).pack(anchor="w")
        ttk.Button(dialog, text="Locate selected on canvas", command=lambda: focus(None)).pack(anchor="e", padx=12, pady=(0, 12))
        target_index = None
        if focus_line is not None:
            target_index = next((i for i, issue in enumerate(issues) if issue.line_id == focus_line), None)
        elif focus_zone is not None:
            target_index = next((i for i, issue in enumerate(issues) if issue.zone_id == focus_zone), None)
        if target_index is not None:
            rows.selection_set(target_index)
            rows.see(target_index)
            rows.focus_set()

    def focus_issue(self, issue):
        """Map a preflight objection back to its canvas zone and cut line."""
        self.signature.set(issue.signature)
        self.update_sheet_options()
        if issue.sheet is not None:
            self.sheet.set(issue.sheet)
        if issue.side in ("front", "back"):
            self.mode.set(issue.side.capitalize())
        elif self.mode.get() == "Folded":
            self.mode.set("Front")
        self.focus_line = issue.line_id
        self.focus_zone = issue.zone_id
        self.draw()

    def on_canvas_pick(self, _event=None):
        """Clicking a drawn zone or cut line opens the matching objection."""
        if self.archived is not None:
            messagebox.showinfo(
                "Archived proof",
                "This is an archived signed proof. Switch to Current layout to resolve cut-line objections.",
                parent=self.root,
            )
            return
        item = self.canvas.find_withtag("current")
        tags = self.canvas.gettags(item[0]) if item else ()
        line_id = next((tag.split(":", 1)[1] for tag in tags if tag.startswith("cutline:")), None)
        zone_id = next((tag.split(":", 1)[1] for tag in tags if tag.startswith("zone:")), None)
        if line_id or zone_id:
            self.inspect(focus_line=line_id, focus_zone=zone_id)

    def export(self):
        self.require_current()
        if preflight(self.job):
            self.inspect()
            return
        selected = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".zip", filetypes=[("Press package", "*.zip")]
        )
        if selected:
            path = export_job(self.job, selected)
            self.status.set(f"Exported {path.name}")

    def current_signature(self):
        if self.archived is not None:
            return self.archived.signature
        return self.job.layout[self.signature.get() - 1]

    def refresh(self):
        self.root.title(f"FolioImpose   |   {self.job.name}{' *' if self.dirty else ''}")
        if self.archived:
            archived_pages = [(slot.number, slot.page) for slot in self.archived.signature.slots if slot.page]
            display_pages = archived_pages
            allowed = (self.archived.signature.number,)
        else:
            display_pages = list(enumerate(self.job.pages, 1))
            allowed = tuple(item.number for item in self.job.layout)
        self.signature_box.configure(values=allowed)
        if self.signature.get() not in allowed:
            self.signature.set(allowed[0])
        children = self.pages.get_children()
        desired = tuple(page.id for _, page in display_pages)
        if children != desired:
            if children:
                self.pages.delete(*children)
            for page_id in desired:
                self.pages.insert("", "end", iid=page_id)
        for position, page in display_pages:
            self.pages.item(page.id, values=(position, page.title, page.revision))
        self.update_sheet_options()
        self.draw()

    def update_sheet_options(self):
        sheets = tuple(sheet.number for sheet in self.current_signature().sheets)
        self.sheet_box.configure(values=sheets)
        if self.sheet.get() not in sheets:
            self.sheet.set(1)

    def select_signature(self, _=None):
        self.sheet.set(1)
        self.update_sheet_options()
        self.draw()

    def page_selected(self, _):
        selected = self.pages.selection()
        if selected and self.archived is None:
            page_number = int(self.pages.item(selected[0], "values")[0])
            self.signature.set((page_number - 1) // self.job.capacity + 1)
            signature = self.current_signature()
            for sheet in signature.sheets:
                for mode, placements in (("Front", sheet.front), ("Back", sheet.back)):
                    if any(p.slot.page is not None and p.slot.page.id == selected[0] for p in placements):
                        self.sheet.set(sheet.number)
                        if self.mode.get() != "Folded":
                            self.mode.set(mode)
        self.update_sheet_options()
        self.draw()

    def draw(self, _=None):
        self.canvas.delete("all")
        signature = self.current_signature()
        approval = self.archived or self.job.approval_for(signature)
        view = "Archived proof" if self.archived else "Signature"
        self.caption.set(f"{view} {signature.number}   ·   {signature.stock.name}")
        state = f"Signed by {approval.signer}   ·   {approval.digest[:12]}" if approval else "Proof required"
        plan = evaluate_signature(signature, self.job.press)
        self.current_plan = plan
        if plan.conflicts:
            cut_state = f"Cut lines {len(plan.lines)} · {len(plan.conflicts)} BLOCKED conflict(s)"
        else:
            cut_state = f"Cut lines {len(plan.lines)} · no zone conflict"
        self.status.set(f"{state}   ·   {signature.capacity} binding slots   ·   {cut_state}")
        if self.mode.get() == "Folded":
            self.draw_folded(signature)
        else:
            self.draw_sheet(signature, plan)

    def sheet_transform(self, stock):
        canvas, width, height = self.canvas, stock.width, stock.height
        cw, ch = canvas.winfo_width(), canvas.winfo_height()
        scale = max(0.05, min((cw - 44) / stock.width, (ch - 62) / stock.height))
        x = (cw - stock.width * scale) / 2
        y = (ch - stock.height * scale) / 2
        return scale, x, y

    def draw_sheet(self, signature, plan=None):
        canvas, stock = self.canvas, signature.stock
        scale, x, y = self.sheet_transform(stock)
        right, bottom = x + stock.width * scale, y + stock.height * scale
        canvas.create_rectangle(x, y, right, bottom, fill=PAPER, outline=INK)
        if plan is None:
            plan = evaluate_signature(signature, self.job.press)
        self.draw_zones(plan, x, y, scale)
        allowance = stock.margin * scale
        canvas.create_rectangle(x + allowance, y + allowance, right - allowance, bottom - allowance,
                                outline="#89998e", dash=(4, 3))
        fold = (x + right) / 2
        canvas.create_line(fold, y, fold, bottom, fill=INK, dash=(3, 3))
        sheet = signature.sheets[self.sheet.get() - 1]
        side = self.mode.get().lower()
        canvas.create_text(x, y - 12, anchor="w", fill=INK,
                           text=f"Sheet {sheet.number}  ·  {side}  ·  {stock.width} × {stock.height} mm"
                                f"   —   blue: slitter cut lines, red: blocked")
        selected = self.pages.selection()
        for placement in getattr(sheet, side):
            slot, rect = placement.slot, placement.trim
            center = (x + fold) / 2 if placement.panel == "left" else (fold + right) / 2
            if rect is None:
                canvas.create_text(center, (y + bottom) / 2, text=f"Padding · slot {slot.binding}", fill=INK)
                continue
            x0, y0 = x + rect.x * scale, y + rect.y * scale
            x1, y1 = x0 + rect.width * scale, y0 + rect.height * scale
            active = bool(selected and slot.page.id == selected[0])
            outline = "#9e3f22" if not trim_fits(placement, stock) else BAND
            canvas.create_rectangle(x0, y0, x1, y1, fill="#f0f3eb", outline=outline, width=3 if active else 1)
            mirrored = placement.rotation == 180
            band_height = (y1 - y0) * 0.18
            band_top, band_bottom = (y1 - band_height, y1) if mirrored else (y0, y0 + band_height)
            canvas.create_rectangle(x0, band_top, x1, band_bottom, fill=BAND, width=0)
            canvas.create_text((x0 + x1) / 2, (band_top + band_bottom) / 2,
                               text=f"{slot.number} · {slot.page.title}", width=max(1, x1 - x0 - 8),
                               angle=placement.rotation, justify="center", fill="white")
            if y1 - y0 > 80:
                canvas.create_text((x0 + x1) / 2, (y0 + y1) / 2,
                                   text="\n".join(slot.page.lines), width=max(1, x1 - x0 - 14),
                                   angle=placement.rotation, justify="center", fill=INK)
        self.draw_cut_lines(plan, sheet.number, side, x, y, scale)
        self.draw_focus_marks(plan, x, y, scale)

    def draw_zones(self, plan, ox, oy, scale):
        """Paint the device no-ink bands with stable zone tags and labels."""
        canvas = self.canvas
        for zone in plan.zones:
            rect = zone.rect
            zx0, zy0 = ox + rect.x * scale, oy + rect.y * scale
            zx1, zy1 = zx0 + rect.width * scale, zy0 + rect.height * scale
            if zone.kind == "gripper":
                fill, edge_color, stipple = ZONE_GRIPPER_FILL, ZONE_GRIPPER_EDGE, "gray12"
                label = f"GRIPPER NO-INK · {zone.id} · {rect.width if zone.edge in ('top', 'bottom') else rect.height:g} mm"
            else:
                fill, edge_color, stipple = ZONE_FOLD_FILL, ZONE_FOLD_EDGE, "gray12"
                label = f"FOLD GUARD (SPINE) · {zone.id} · {rect.width:g} mm"
            tags = ("noink-zone", f"zone:{zone.id}")
            canvas.create_rectangle(zx0, zy0, zx1, zy1, fill=fill, outline=edge_color,
                                    width=1.5, dash=(5, 3), stipple=stipple, tags=tags)
            # Label inside the band when there is room; otherwise just inside
            # the sheet edge so the stable zone id stays visible.
            cx, cy = (zx0 + zx1) / 2, (zy0 + zy1) / 2
            font = ("TkDefaultFont", 8, "bold")
            if zone.kind == "fold_guard" and (zy1 - zy0) > (zx1 - zx0) * 3:
                canvas.create_text(cx, cy, text=label, angle=90, fill=edge_color,
                                   font=font, tags=tags, justify="center")
            elif zx1 - zx0 >= 110 or zy1 - zy0 >= 16:
                canvas.create_text(cx, cy, text=label, fill=edge_color, font=font,
                                   tags=tags, justify="center", width=max(40, min(zx1 - zx0 - 6, 260)))
            else:
                canvas.create_text(min(zx0 + 6, self.canvas.winfo_width() - 190),
                                   max(zy0 + 9, oy + 10), anchor="w", text=label,
                                   fill=edge_color, font=font, tags=tags)

    def draw_cut_lines(self, plan, sheet_number, side, ox, oy, scale):
        """Draw every planned cut line with its real mm stroke width.

        The conflict decision comes from ``cutlines.evaluate_signature`` —
        the exact same plan preflight, signing and export use.
        """
        canvas = self.canvas
        conflict_ids = {conflict.line.id for conflict in plan.conflicts}
        for line in plan.lines_for(sheet_number, side):
            x1 = ox + line.x1 * scale
            y1 = oy + line.y1 * scale
            x2 = ox + line.x2 * scale
            y2 = oy + line.y2 * scale
            width_px = max(1.0, line.width * scale)
            tags = ("cutline", f"cutline:{line.id}", f"physical:{line.physical_id}")
            if line.id in conflict_ids:
                canvas.create_line(x1, y1, x2, y2, fill="#f6c6bd", width=width_px + 7,
                                    capstyle="round", tags=tags)
                canvas.create_line(x1, y1, x2, y2, fill=CUT_CONFLICT, width=max(2.2, width_px),
                                   capstyle="butt", tags=(*tags, "conflict-line"))
                midx, midy = (x1 + x2) / 2, (y1 + y2) / 2
                canvas.create_text(midx, midy - 10, text=f"BLOCKED {line.id}", fill=CUT_CONFLICT,
                                   font=("TkDefaultFont", 8, "bold"), tags=tags, justify="center")
                for px, py in ((x1, y1), (x2, y2)):
                    canvas.create_oval(px - 3.5, py - 3.5, px + 3.5, py + 3.5,
                                       fill=CUT_CONFLICT, outline="white", tags=tags)
            else:
                canvas.create_line(x1, y1, x2, y2, fill=CUT_LINE, width=width_px,
                                   capstyle="butt", tags=tags)

    def draw_focus_marks(self, plan, ox, oy, scale):
        """Highlight the zone/line named by the selected preflight objection."""
        canvas = self.canvas
        if self.focus_zone:
            zone = plan.zone(self.focus_zone)
            if zone is not None:
                rect = zone.rect
                canvas.create_rectangle(
                    ox + rect.x * scale - 2, oy + rect.y * scale - 2,
                    ox + (rect.x + rect.width) * scale + 2, oy + (rect.y + rect.height) * scale + 2,
                    outline=FOCUS, width=3, dash=(6, 3), tags=("focus-mark",),
                )
        if self.focus_line:
            line = plan.line(self.focus_line)
            if line is not None:
                x1 = ox + line.x1 * scale
                y1 = oy + line.y1 * scale
                x2 = ox + line.x2 * scale
                y2 = oy + line.y2 * scale
                half = max(4.0, line.width * scale / 2 + 4)
                if line.orientation == "horizontal":
                    box = (min(x1, x2) - 3, y1 - half, max(x1, x2) + 3, y1 + half)
                else:
                    box = (x1 - half, min(y1, y2) - 3, x1 + half, max(y1, y2) + 3)
                canvas.create_rectangle(*box, outline=FOCUS, width=3, dash=(5, 2), tags=("focus-mark",))
                canvas.create_text((box[0] + box[2]) / 2, box[1] - 8,
                                   text=f"Objection line · {line.id}", fill=FOCUS,
                                   font=("TkDefaultFont", 9, "bold"), tags=("focus-mark",))

    def draw_folded(self, signature):
        canvas = self.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        columns = 4
        rows = (signature.capacity + columns - 1) // columns
        cell_width, cell_height = max(1, (width - 32) / columns), max(1, (height - 52) / rows)
        canvas.create_text(16, 18, anchor="w", fill=INK, text="Folded reading order")
        sources = {
            placement.slot.binding: (sheet.number, side, placement.panel)
            for sheet in signature.sheets
            for side in ("front", "back")
            for placement in getattr(sheet, side)
        }
        selected = self.pages.selection()
        for i, slot in enumerate(signature.slots):
            x = 16 + i % columns * cell_width
            y = 34 + i // columns * cell_height
            right, bottom = x + cell_width - 5, y + cell_height - 5
            tag = f"binding-{slot.binding}"
            active = bool(slot.page and selected and slot.page.id == selected[0])
            canvas.create_rectangle(x, y, right, bottom, fill=PAPER if slot.page else WASH,
                                    outline=BAND, width=3 if active else 1, tags=(tag,))
            label = f"{slot.number}\n{slot.page.title}" if slot.page else "Padding"
            sheet, side, panel = sources[slot.binding]
            canvas.create_text((x + right) / 2, (y + bottom) / 2, justify="center", fill=INK,
                               width=max(1, cell_width - 12),
                               text=f"{label}\nSheet {sheet} · {side} {panel}", tags=(tag,))
            if slot.page is not None:
                canvas.tag_bind(tag, "<Button-1>", lambda _, page_id=slot.page.id: self.focus_page(page_id))

    def focus_page(self, page_id):
        self.pages.selection_set(page_id)
        self.pages.see(page_id)


def cut_check(project):
    """Headless cutting preflight used by scripts and verification."""
    job = Job.read(Path(project))
    blocked = False
    for signature, plan in ((sig, evaluate_signature(sig, job.press)) for sig in job.layout):
        print(f"Signature {signature.number}: {len(plan.lines)} cut lines, "
              f"{len(plan.zones)} no-ink zones, {len(plan.conflicts)} conflict(s)")
        for zone in plan.zones:
            rect = zone.rect
            print(f"  zone {zone.id} [{zone.kind}] rect=({rect.x:g},{rect.y:g},"
                  f"{rect.width:g},{rect.height:g})")
        for conflict in plan.conflicts:
            blocked = True
            print(f"  BLOCK {conflict.message}")
    return 1 if blocked else 0


def main():
    parser = argparse.ArgumentParser(description="Open the FolioImpose desktop workbench")
    parser.add_argument("project", type=Path, nargs="?", default=SAMPLES / "field-notes.json")
    parser.add_argument("--cut-check", action="store_true",
                        help="Print cut-line zone conflicts for the project and exit")
    args = parser.parse_args()
    if args.cut_check:
        sys.exit(cut_check(args.project))
    job = Job.read(args.project)
    root = tk.Tk()
    Workbench(root, args.project, job)
    root.mainloop()
