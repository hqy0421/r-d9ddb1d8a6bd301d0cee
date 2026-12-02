"""Stable logical page order and editor-approved replacement material."""

from dataclasses import dataclass, replace


def identifier(value, label):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"Invalid {label}")
    return value


def printable(value, label):
    if not isinstance(value, str) or not value.strip() or not value.isascii() or not value.isprintable():
        raise ValueError(f"{label} must be nonempty printable ASCII")
    return value


def dimension(value, label):
    if type(value) is not int or not 1 <= value <= 4000:
        raise ValueError(f"{label} must be an integer in 1..4000 mm")
    return value


@dataclass(frozen=True)
class Page:
    id: str
    revision: str
    title: str
    lines: tuple[str, ...]
    width: int
    height: int

    @classmethod
    def read(cls, data):
        lines = data["lines"]
        if not isinstance(lines, list) or len(lines) > 8:
            raise ValueError("Page artwork must have up to eight text lines")
        return cls(
            identifier(data["id"], "page ID"),
            identifier(data["revision"], "page revision"),
            printable(data["title"], "Page title"),
            tuple(printable(line, "Artwork line") for line in lines),
            dimension(data["width"], "Trim width"),
            dimension(data["height"], "Trim height"),
        )

    def record(self):
        return {
            "id": self.id, "revision": self.revision, "title": self.title,
            "lines": list(self.lines), "width": self.width, "height": self.height,
        }


def read_pages(records):
    if not isinstance(records, list) or not records:
        raise ValueError("A manuscript needs at least one logical page")
    pages = tuple(Page.read(record) for record in records)
    if len({page.id for page in pages}) != len(pages):
        raise ValueError("Logical page IDs must be unique")
    return pages


def substitute(pages, target, replacement):
    if target != replacement.id:
        raise ValueError("Replacement must name the selected logical page")
    for index, page in enumerate(pages):
        if page.id == target:
            if page == replacement:
                return pages
            if page.revision == replacement.revision:
                raise ValueError("Changed artwork needs a new revision")
            return pages[:index] + (replace(replacement, id=page.id),) + pages[index + 1:]
    raise ValueError(f"No logical page {target}")
