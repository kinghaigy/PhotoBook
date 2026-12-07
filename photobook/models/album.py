"""Core album project model stored in portable PhotoBook.json files with relative photo paths."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .book_format import BookFormat
from .rich_text import rich_text_to_plain
from .templates import get_template

ALBUM_SCHEMA_VERSION = 1
DEFAULT_PROJECT_FILENAME = "PhotoBook.json"
STORAGE_MODE_RELATIVE = "relative"
STORAGE_MODE_ABSOLUTE = "absolute"

# Special page indices for Front Cover, Spine, and Back Cover (interior pages are 0..N-1)
PAGE_IDX_FRONT_COVER = -1
PAGE_IDX_SPINE = -2
PAGE_IDX_BACK_COVER = -3
COVER_PAGE_INDICES = (PAGE_IDX_FRONT_COVER, PAGE_IDX_SPINE, PAGE_IDX_BACK_COVER)

SUPPORTED_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".tif",
        ".tiff",
        ".bmp",
        ".heic",
        ".heif",
        ".avif",
        ".jxl",
        ".gif",
    }
)


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _parse_exif_datetime(raw: str) -> str | None:
    raw = raw.strip().rstrip("\x00")
    if not raw:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).isoformat()
        except ValueError:
            continue
    return None


def extract_image_metadata(path: Path) -> tuple[str, int, int]:
    """Return (taken_at_iso, oriented_width, oriented_height) for an image file."""
    taken_at: str | None = None
    width = 0
    height = 0
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if exif:
                # Check Exif SubIFD (0x8769) first for DateTimeOriginal (36867) / DateTimeDigitized (36868)
                try:
                    sub_ifd = exif.get_ifd(0x8769)
                except Exception:
                    sub_ifd = {}
                for tag_id in (36867, 36868):
                    val = sub_ifd.get(tag_id) if isinstance(sub_ifd, dict) else None
                    if isinstance(val, str):
                        taken_at = _parse_exif_datetime(val)
                        if taken_at:
                            break
                if not taken_at:
                    for tag_id in (36867, 36868, 306):
                        val = exif.get(tag_id)
                        if isinstance(val, str):
                            taken_at = _parse_exif_datetime(val)
                            if taken_at:
                                break
                orientation = exif.get(274, 1)
            else:
                orientation = 1
            width, height = img.size
            if orientation in (5, 6, 7, 8):
                width, height = height, width
    except Exception:
        # Fallback if Pillow cannot decode an exotic format (e.g. HEIC/RAW handled by Qt)
        pass

    if not taken_at:
        try:
            mtime = path.stat().st_mtime
            taken_at = datetime.fromtimestamp(mtime).replace(microsecond=0).isoformat()
        except OSError:
            taken_at = _now_iso()

    return taken_at, width, height


def compute_file_fingerprint(path: Path) -> tuple[int, str]:
    """Compute a fast, strictly read-only (file_size, quick_hash) fingerprint for Path Fixer matching."""
    chunk_size = 65536
    try:
        size = path.stat().st_size
        h = hashlib.sha256()
        h.update(str(size).encode("ascii"))
        with path.open("rb") as fh:
            head = fh.read(chunk_size)
            h.update(head)
            if size > chunk_size:
                fh.seek(max(chunk_size, size - chunk_size))
                h.update(fh.read(chunk_size))
        return size, h.hexdigest()[:24]
    except OSError:
        return 0, ""


def copy_photo_into_project_folder(src_path: Path, project_dir: Path) -> Path:
    """
    Safely copy an external photo next to PhotoBook.json in Collaborative mode.
    - If src_path is already inside project_dir, returns it without duplicating.
    - If an identical file (same size & quick_hash) already exists at destination, reuses it.
    - If a different file has the same name, picks a unique suffix (_2, _3, ...) — never overwrites!
    - Source file is strictly read-only; shutil.copy2 preserves timestamps.
    """
    src = Path(src_path).resolve()
    dest_root = Path(project_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    try:
        src.relative_to(dest_root)
        return src
    except ValueError:
        pass

    src_fp = compute_file_fingerprint(src)
    stem = src.stem
    suffix = src.suffix
    candidate = dest_root / src.name
    counter = 2
    while candidate.exists():
        if candidate.is_file() and src_fp[0] > 0 and compute_file_fingerprint(candidate) == src_fp:
            return candidate
        candidate = dest_root / f"{stem}_{counter}{suffix}"
        counter += 1

    shutil.copy2(src, candidate)
    return candidate


def format_display_date(iso_str: str) -> str:
    if not iso_str:
        return "Unknown date"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%d %b %Y, %H:%M")
    except ValueError:
        return iso_str


def format_short_date(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%d %b %Y")
    except ValueError:
        return iso_str[:10]


def format_dd_mm_yyyy(iso_str: str) -> str:
    """Format an ISO date/datetime string as DD-MM-YYYY for photo captions."""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%d-%m-%Y")
    except ValueError:
        try:
            d = date.fromisoformat(iso_str[:10])
            return d.strftime("%d-%m-%Y")
        except ValueError:
            return ""


def calculate_age_label(birthdate_iso: str, photo_date_iso: str) -> str | None:
    """
    Compute human-readable calendar age on photo_date_iso, or None if before birth.

    Shows years and months up to 5 years old; at 5 years and older, shows whole years only.
    """
    if not birthdate_iso or not photo_date_iso:
        return None
    try:
        birth = date.fromisoformat(birthdate_iso[:10])
        taken = date.fromisoformat(photo_date_iso[:10])
    except ValueError:
        return None

    if taken < birth:
        return None

    years = taken.year - birth.year
    months = taken.month - birth.month
    if taken.day < birth.day:
        months -= 1
    if months < 0:
        years -= 1
        months += 12

    if years == 0 and months == 0:
        days = (taken - birth).days
        if days == 0:
            return "Newborn"
        return "1 day" if days == 1 else f"{days} days"

    if years >= 5:
        return f"{years} yrs"

    parts: list[str] = []
    if years > 0:
        parts.append("1 yr" if years == 1 else f"{years} yrs")
    if months > 0:
        parts.append("1 mo" if months == 1 else f"{months} mos")
    return " ".join(parts)


@dataclass
class FamilyMember:
    """A family member whose birthdate is used to compute photo ages from EXIF."""

    name: str
    birthdate: str  # YYYY-MM-DD
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def age_on(self, photo_date_iso: str) -> str | None:
        return calculate_age_label(self.birthdate, photo_date_iso)

    def clone(self) -> FamilyMember:
        return FamilyMember(
            name=self.name,
            birthdate=self.birthdate,
            id=self.id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "birthdate": self.birthdate,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FamilyMember:
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name", "")).strip(),
            birthdate=str(data.get("birthdate", "")).strip(),
        )


@dataclass
class PhotoItem:
    """A single photo in the album, referenced by relative (Collaborative) or absolute (Solo) POSIX path."""

    rel_path: str
    taken_at: str = ""
    date_override: str | None = None
    tags: list[str] = field(default_factory=list)
    included: bool = True
    caption: str = ""
    width: int = 0
    height: int = 0
    rotation: int = 0  # Non-destructive clockwise rotation in degrees: 0, 90, 180, 270
    file_size: int = 0
    quick_hash: str = ""

    def rotate(self, delta_deg: int) -> int:
        """Rotate photo non-destructively by a multiple of 90 degrees clockwise."""
        self.rotation = (self.rotation + int(delta_deg)) % 360
        return self.rotation

    @property
    def display_dimensions(self) -> tuple[int, int]:
        if self.rotation % 180 == 90:
            return (self.height, self.width)
        return (self.width, self.height)

    @property
    def effective_date(self) -> str:
        return self.date_override or self.taken_at or ""

    @property
    def filename(self) -> str:
        return Path(self.rel_path).name

    def add_tag(self, tag: str) -> bool:
        cleaned = tag.strip()
        if not cleaned:
            return False
        lower_map = {t.lower(): t for t in self.tags}
        if cleaned.lower() in lower_map:
            return False
        self.tags.append(cleaned)
        return True

    def remove_tag(self, tag: str) -> bool:
        target = tag.strip().lower()
        before = len(self.tags)
        self.tags = [t for t in self.tags if t.lower() != target]
        return len(self.tags) != before

    def has_tag(self, tag: str) -> bool:
        target = tag.strip().lower()
        return any(t.lower() == target for t in self.tags)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "rel_path": self.rel_path,
            "taken_at": self.taken_at,
            "tags": list(self.tags),
            "included": self.included,
            "caption": self.caption,
            "width": self.width,
            "height": self.height,
        }
        if self.date_override:
            d["date_override"] = self.date_override
        if self.rotation % 360 != 0:
            d["rotation"] = self.rotation % 360
        if self.file_size > 0:
            d["file_size"] = self.file_size
        if self.quick_hash:
            d["quick_hash"] = self.quick_hash
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PhotoItem:
        return cls(
            rel_path=str(data["rel_path"]).replace("\\", "/"),
            taken_at=str(data.get("taken_at", "")),
            date_override=data.get("date_override"),
            tags=[str(t) for t in data.get("tags", []) if str(t).strip()],
            included=bool(data.get("included", True)),
            caption=str(data.get("caption", "")),
            width=int(data.get("width", 0)),
            height=int(data.get("height", 0)),
            rotation=int(data.get("rotation", 0)) % 360,
            file_size=int(data.get("file_size", 0)),
            quick_hash=str(data.get("quick_hash", "")),
        )


@dataclass
class SlotPlacement:
    """Photo or story text placement, crop/pan transform, caption toggle, and people-age selection."""

    photo_rel_path: str | None = None
    show_caption: bool = True
    caption_override: str | None = None
    zoom: float = 1.0  # >= 1.0 (1.0 = cover-fit tightly inside crop slot)
    pan_x: float = 0.0  # normalized [-1.0, 1.0] across available horizontal slack
    pan_y: float = 0.0  # normalized [-1.0, 1.0] across available vertical slack
    show_date: bool = False
    shown_people_ids: list[str] = field(default_factory=list)
    # Overlay caption box theme on No-Padding pages: None = inherit page default, or "dark" / "light"
    caption_box_style: str | None = None
    # Story / title text fields (used when template SlotSpec.kind == "text")
    text_heading: str = ""
    text_body: str = ""
    text_align: str = "center"  # "left", "center", "right", "justify"
    text_valign: str | None = None  # None = template default ("center"), or "top", "center", "bottom"
    text_font_size_pt: float | None = None

    def clamp(self) -> None:
        self.zoom = max(1.0, min(6.0, float(self.zoom)))
        self.pan_x = max(-1.0, min(1.0, float(self.pan_x)))
        self.pan_y = max(-1.0, min(1.0, float(self.pan_y)))
        if self.text_font_size_pt is not None:
            self.text_font_size_pt = max(7.0, min(48.0, float(self.text_font_size_pt)))

    def reset_crop(self) -> None:
        self.zoom = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0

    def clone(self) -> SlotPlacement:
        return SlotPlacement(
            photo_rel_path=self.photo_rel_path,
            show_caption=self.show_caption,
            caption_override=self.caption_override,
            zoom=self.zoom,
            pan_x=self.pan_x,
            pan_y=self.pan_y,
            show_date=self.show_date,
            shown_people_ids=list(self.shown_people_ids),
            caption_box_style=self.caption_box_style,
            text_heading=self.text_heading,
            text_body=self.text_body,
            text_align=self.text_align,
            text_valign=self.text_valign,
            text_font_size_pt=self.text_font_size_pt,
        )

    def to_dict(self) -> dict[str, Any]:
        self.clamp()
        d: dict[str, Any] = {
            "photo_rel_path": self.photo_rel_path,
            "show_caption": self.show_caption,
            "zoom": round(self.zoom, 4),
            "pan_x": round(self.pan_x, 4),
            "pan_y": round(self.pan_y, 4),
        }
        if self.caption_override is not None:
            d["caption_override"] = self.caption_override
        if self.show_date:
            d["show_date"] = True
        if self.shown_people_ids:
            d["shown_people_ids"] = list(self.shown_people_ids)
        if self.caption_box_style in ("dark", "light"):
            d["caption_box_style"] = self.caption_box_style
        if self.text_heading:
            d["text_heading"] = self.text_heading
        if self.text_body:
            d["text_body"] = self.text_body
        if self.text_align != "center":
            d["text_align"] = self.text_align
        if self.text_valign is not None:
            d["text_valign"] = self.text_valign
        if self.text_font_size_pt is not None:
            d["text_font_size_pt"] = round(self.text_font_size_pt, 1)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SlotPlacement:
        p = data.get("photo_rel_path")
        raw_size = data.get("text_font_size_pt")
        raw_box = data.get("caption_box_style")
        slot = cls(
            photo_rel_path=str(p).replace("\\", "/") if p else None,
            show_caption=bool(data.get("show_caption", True)),
            caption_override=data.get("caption_override"),
            zoom=float(data.get("zoom", 1.0)),
            pan_x=float(data.get("pan_x", 0.0)),
            pan_y=float(data.get("pan_y", 0.0)),
            show_date=bool(data.get("show_date", False)),
            shown_people_ids=[str(pid) for pid in data.get("shown_people_ids", []) if str(pid).strip()],
            caption_box_style=str(raw_box) if raw_box in ("dark", "light") else None,
            text_heading=str(data.get("text_heading", "")),
            text_body=str(data.get("text_body", "")),
            text_align=str(data.get("text_align", "center")),
            text_valign=str(data["text_valign"]) if data.get("text_valign") else None,
            text_font_size_pt=float(raw_size) if raw_size is not None else None,
        )
        slot.clamp()
        return slot


@dataclass
class BookPage:
    """A single page in the photobook."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    template_id: str = "grid_2x2"
    title: str = ""
    show_title: bool = True
    show_page_number: bool = True
    no_padding: bool = False
    overlay_box_style: str = "dark"  # "dark" (white text on dark box) or "light" (dark text on white box)
    text_color_mode: str = "auto"  # "auto" (WCAG contrast from BG), "dark", or "light"
    slots: list[SlotPlacement] = field(default_factory=list)
    background_override: str | None = None

    def effective_caption_box_style(self, slot: SlotPlacement | None = None) -> str:
        if slot is not None and slot.caption_box_style in ("dark", "light"):
            return slot.caption_box_style
        return "light" if self.overlay_box_style == "light" else "dark"

    def ensure_slot_count(self) -> None:
        tmpl = get_template(self.template_id)
        needed = tmpl.slot_count
        while len(self.slots) < needed:
            self.slots.append(SlotPlacement())
        if len(self.slots) > needed:
            self.slots = self.slots[:needed]

    def set_template(self, new_template_id: str) -> None:
        """Switch layout template while preserving existing photos in photo slots and story text in text slots."""
        old_tmpl = get_template(self.template_id)
        legacy_full_bleed = new_template_id == "full_bleed"
        new_tmpl = get_template(new_template_id)
        self.ensure_slot_count()

        old_photo_slots: list[SlotPlacement] = []
        old_text_slots: list[SlotPlacement] = []
        for idx, spec in enumerate(old_tmpl.slots):
            slot = self.slots[idx]
            if spec.kind == "text":
                if slot.text_heading.strip() or rich_text_to_plain(slot.text_body).strip():
                    old_text_slots.append(slot.clone())
            else:
                if slot.photo_rel_path:
                    old_photo_slots.append(slot.clone())

        self.template_id = new_tmpl.id
        if legacy_full_bleed:
            self.no_padding = True
            self.show_title = False
        self.show_page_number = False if (self.no_padding or new_tmpl.hide_page_number_by_default) else True
        if new_tmpl.hide_page_title_by_default:
            self.show_title = False
        new_slots: list[SlotPlacement] = []
        photo_iter = iter(old_photo_slots)
        text_iter = iter(old_text_slots)
        for spec in new_tmpl.slots:
            if spec.kind == "text":
                existing = next(text_iter, None)
                if existing is not None:
                    new_slots.append(existing)
                else:
                    new_slots.append(SlotPlacement(text_align="center"))
            else:
                existing = next(photo_iter, None)
                if existing is not None:
                    existing.clamp()
                    new_slots.append(existing)
                else:
                    new_slots.append(SlotPlacement())
        self.slots = new_slots

    def swap_slots(self, index_a: int, index_b: int) -> bool:
        self.ensure_slot_count()
        if index_a == index_b:
            return False
        if not (0 <= index_a < len(self.slots) and 0 <= index_b < len(self.slots)):
            return False
        tmpl = get_template(self.template_id)
        if tmpl.slots[index_a].kind != tmpl.slots[index_b].kind:
            return False
        self.slots[index_a], self.slots[index_b] = self.slots[index_b], self.slots[index_a]
        return True

    def clone(self) -> BookPage:
        return BookPage(
            id=uuid.uuid4().hex[:10],
            template_id=self.template_id,
            title=self.title,
            show_title=self.show_title,
            show_page_number=self.show_page_number,
            no_padding=self.no_padding,
            overlay_box_style=self.overlay_box_style,
            text_color_mode=self.text_color_mode,
            slots=[s.clone() for s in self.slots],
            background_override=self.background_override,
        )

    def to_dict(self) -> dict[str, Any]:
        self.ensure_slot_count()
        d: dict[str, Any] = {
            "id": self.id,
            "template_id": self.template_id,
            "title": self.title,
            "show_title": self.show_title,
            "slots": [s.to_dict() for s in self.slots],
        }
        if not self.show_page_number:
            d["show_page_number"] = False
        if self.no_padding:
            d["no_padding"] = True
        if self.overlay_box_style == "light":
            d["overlay_box_style"] = "light"
        if self.text_color_mode in ("dark", "light"):
            d["text_color_mode"] = self.text_color_mode
        if self.background_override:
            d["background_override"] = self.background_override
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BookPage:
        raw_tmpl_id = str(data.get("template_id", "grid_2x2"))
        legacy_full_bleed = raw_tmpl_id == "full_bleed"
        tmpl = get_template(raw_tmpl_id)
        no_pad = bool(data.get("no_padding", legacy_full_bleed))
        default_show_pn = not (no_pad or tmpl.hide_page_number_by_default)
        default_show_title = False if legacy_full_bleed else (not tmpl.hide_page_title_by_default)
        raw_obs = data.get("overlay_box_style", "dark")
        raw_tcm = data.get("text_color_mode", "auto")
        page = cls(
            id=str(data.get("id") or uuid.uuid4().hex[:10]),
            template_id=tmpl.id,
            title=str(data.get("title", "")),
            show_title=bool(data.get("show_title", default_show_title)),
            show_page_number=bool(data.get("show_page_number", default_show_pn)),
            no_padding=no_pad,
            overlay_box_style="light" if raw_obs == "light" else "dark",
            text_color_mode=raw_tcm if raw_tcm in ("auto", "dark", "light") else "auto",
            slots=[SlotPlacement.from_dict(s) for s in data.get("slots", [])],
            background_override=data.get("background_override"),
        )
        page.ensure_slot_count()
        return page


@dataclass
class BookCoverSpec:
    """Cover & spine physical specification (Hardcover or Paperback)."""

    binding_type: str = "hardcover"  # "hardcover" (20 mm wrap bleed + 5 mm hinges) or "paperback" (3 mm bleed)
    layout_style: str = "framed"  # Legacy cover wrap preset ("framed", "full_bleed", "minimal_text", "photo_only")
    spine_width_mm: float = 12.0
    background_color: str = "#FFFFFF"
    text_color: str = "#1F2328"
    front_title: str = ""
    front_subtitle: str = ""
    front_photo_rel_path: str | None = None
    front_photo_full_bleed: bool = False
    front_zoom: float = 1.0
    front_pan_x: float = 0.0
    front_pan_y: float = 0.0
    spine_text: str = ""
    back_photo_rel_path: str | None = None
    back_zoom: float = 1.0
    back_pan_x: float = 0.0
    back_pan_y: float = 0.0
    back_text: str = ""

    def clamp_crops(self) -> None:
        self.front_zoom = max(1.0, min(6.0, float(self.front_zoom)))
        self.front_pan_x = max(-1.0, min(1.0, float(self.front_pan_x)))
        self.front_pan_y = max(-1.0, min(1.0, float(self.front_pan_y)))
        self.back_zoom = max(1.0, min(6.0, float(self.back_zoom)))
        self.back_pan_x = max(-1.0, min(1.0, float(self.back_pan_x)))
        self.back_pan_y = max(-1.0, min(1.0, float(self.back_pan_y)))

    def reset_front_crop(self) -> None:
        self.front_zoom = 1.0
        self.front_pan_x = 0.0
        self.front_pan_y = 0.0

    def reset_back_crop(self) -> None:
        self.back_zoom = 1.0
        self.back_pan_x = 0.0
        self.back_pan_y = 0.0

    @property
    def effective_layout_style(self) -> str:
        if self.layout_style in ("framed", "full_bleed", "minimal_text", "photo_only"):
            if self.layout_style == "framed" and self.front_photo_full_bleed:
                return "full_bleed"
            return self.layout_style
        return "full_bleed" if self.front_photo_full_bleed else "framed"

    @property
    def is_hardcover(self) -> bool:
        return self.binding_type == "hardcover"

    @property
    def bleed_mm(self) -> float:
        return 20.0 if self.is_hardcover else 3.0

    @property
    def hinge_mm(self) -> float:
        return 5.0 if self.is_hardcover else 0.0

    @property
    def safe_margin_mm(self) -> float:
        return 8.0 if self.is_hardcover else 5.0

    def trim_size_mm(self, page_w_mm: float, page_h_mm: float) -> tuple[float, float]:
        return (2.0 * page_w_mm + max(0.0, self.spine_width_mm), page_h_mm)

    def sheet_size_mm(self, page_w_mm: float, page_h_mm: float) -> tuple[float, float]:
        tw, th = self.trim_size_mm(page_w_mm, page_h_mm)
        b = self.bleed_mm
        return (tw + 2.0 * b, th + 2.0 * b)

    @staticmethod
    def estimate_spine_mm(page_count: int, binding_type: str = "hardcover") -> float:
        """Approximate spine width in mm (assuming ~150 gsm photobook stock); verify with your printer."""
        leaves = max(1, (page_count + 1) // 2)
        paper_mm = leaves * 0.135
        boards_mm = 4.5 if binding_type == "hardcover" else 0.6
        return round(max(3.0, paper_mm + boards_mm), 1)

    def clone(self) -> BookCoverSpec:
        return BookCoverSpec.from_dict(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        self.clamp_crops()
        d: dict[str, Any] = {
            "binding_type": self.binding_type,
            "layout_style": self.effective_layout_style,
            "spine_width_mm": self.spine_width_mm,
            "background_color": self.background_color,
            "text_color": self.text_color,
            "front_title": self.front_title,
            "front_subtitle": self.front_subtitle,
            "front_photo_rel_path": self.front_photo_rel_path,
            "front_photo_full_bleed": self.effective_layout_style in ("full_bleed", "photo_only"),
            "spine_text": self.spine_text,
            "back_photo_rel_path": self.back_photo_rel_path,
            "back_text": self.back_text,
        }
        if self.front_zoom != 1.0 or self.front_pan_x != 0.0 or self.front_pan_y != 0.0:
            d["front_zoom"] = round(self.front_zoom, 4)
            d["front_pan_x"] = round(self.front_pan_x, 4)
            d["front_pan_y"] = round(self.front_pan_y, 4)
        if self.back_zoom != 1.0 or self.back_pan_x != 0.0 or self.back_pan_y != 0.0:
            d["back_zoom"] = round(self.back_zoom, 4)
            d["back_pan_x"] = round(self.back_pan_x, 4)
            d["back_pan_y"] = round(self.back_pan_y, 4)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> BookCoverSpec:
        if not isinstance(data, dict):
            return cls()
        bt = str(data.get("binding_type", "hardcover"))
        if bt not in ("hardcover", "paperback"):
            bt = "hardcover"
        full_bleed_flag = bool(data.get("front_photo_full_bleed", False))
        raw_style = data.get("layout_style")
        if raw_style in ("framed", "full_bleed", "minimal_text", "photo_only"):
            style = str(raw_style)
        else:
            style = "full_bleed" if full_bleed_flag else "framed"
        spec = cls(
            binding_type=bt,
            layout_style=style,
            spine_width_mm=max(0.0, min(80.0, float(data.get("spine_width_mm", 12.0)))),
            background_color=str(data.get("background_color", "#FFFFFF")),
            text_color=str(data.get("text_color", "#1F2328")),
            front_title=str(data.get("front_title", "")),
            front_subtitle=str(data.get("front_subtitle", "")),
            front_photo_rel_path=data.get("front_photo_rel_path"),
            front_photo_full_bleed=style in ("full_bleed", "photo_only"),
            front_zoom=float(data.get("front_zoom", 1.0)),
            front_pan_x=float(data.get("front_pan_x", 0.0)),
            front_pan_y=float(data.get("front_pan_y", 0.0)),
            spine_text=str(data.get("spine_text", "")),
            back_photo_rel_path=data.get("back_photo_rel_path"),
            back_zoom=float(data.get("back_zoom", 1.0)),
            back_pan_x=float(data.get("back_pan_x", 0.0)),
            back_pan_y=float(data.get("back_pan_y", 0.0)),
            back_text=str(data.get("back_text", "")),
        )
        spec.clamp_crops()
        return spec


def _make_default_front_cover_page(title: str = "") -> BookPage:
    page = BookPage(
        template_id="single_full",
        title=title,
        show_title=bool(title.strip()),
        show_page_number=False,
    )
    page.ensure_slot_count()
    return page


def _make_default_spine_page(title: str = "") -> BookPage:
    page = BookPage(
        template_id="story_full",
        title="",
        show_title=False,
        show_page_number=False,
    )
    page.ensure_slot_count()
    if title.strip() and page.slots:
        page.slots[0].text_heading = title.strip()
        page.slots[0].text_align = "center"
        page.slots[0].text_valign = "center"
    return page


def _make_default_back_cover_page() -> BookPage:
    page = BookPage(
        template_id="story_full",
        title="",
        show_title=False,
        show_page_number=False,
    )
    page.ensure_slot_count()
    return page


def _migrate_legacy_cover_to_pages(
    cover: BookCoverSpec,
    project_name: str,
) -> tuple[BookPage, BookPage, BookPage]:
    """Build initial Front/Spine/Back BookPages from legacy BookCoverSpec fields when upgrading an older JSON."""
    bg_override = cover.background_color if cover.background_color and cover.background_color.upper() != "#FFFFFF" else None

    # Front cover
    if cover.front_photo_rel_path:
        is_fb = cover.effective_layout_style in ("full_bleed", "photo_only")
        front = BookPage(
            template_id="single_full",
            title=cover.front_title or project_name,
            show_title=bool((cover.front_title or "").strip()) and not is_fb,
            show_page_number=False,
            no_padding=is_fb,
            background_override=bg_override,
        )
        front.ensure_slot_count()
        front.slots[0].photo_rel_path = cover.front_photo_rel_path
        front.slots[0].show_caption = False
        front.slots[0].zoom = cover.front_zoom
        front.slots[0].pan_x = cover.front_pan_x
        front.slots[0].pan_y = cover.front_pan_y
    elif cover.front_title.strip() or cover.front_subtitle.strip():
        front = BookPage(
            template_id="title_page",
            title="",
            show_title=False,
            show_page_number=False,
            background_override=bg_override,
        )
        front.ensure_slot_count()
        front.slots[0].text_heading = cover.front_title.strip()
        front.slots[0].text_body = cover.front_subtitle.strip()
    else:
        front = _make_default_front_cover_page(project_name)
        front.background_override = bg_override

    # Spine
    spine = _make_default_spine_page(cover.spine_text or project_name)
    spine.background_override = bg_override

    # Back cover
    if cover.back_photo_rel_path:
        back = BookPage(
            template_id="single_full",
            title="",
            show_title=False,
            show_page_number=False,
            background_override=bg_override,
        )
        back.ensure_slot_count()
        back.slots[0].photo_rel_path = cover.back_photo_rel_path
        back.slots[0].show_caption = bool(cover.back_text.strip())
        back.slots[0].caption_override = cover.back_text.strip() or None
        back.slots[0].zoom = cover.back_zoom
        back.slots[0].pan_x = cover.back_pan_x
        back.slots[0].pan_y = cover.back_pan_y
    else:
        back = _make_default_back_cover_page()
        back.background_override = bg_override
        if cover.back_text.strip() and back.slots:
            back.slots[0].text_body = cover.back_text.strip()

    return front, spine, back


@dataclass
class ProjectSettingsBundle:
    """Reusable non-content settings extracted from an existing PhotoBook.json."""

    source_name: str
    source_path: Path
    book_format: BookFormat
    cover_binding_type: str = "hardcover"
    cover_spine_width_mm: float = 12.0
    cover_background_color: str = "#FFFFFF"
    cover_text_color: str = "#1F2328"
    front_cover_template_id: str = "single_full"
    front_cover_background_override: str | None = None
    spine_template_id: str = "story_full"
    spine_background_override: str | None = None
    back_cover_template_id: str = "story_full"
    back_cover_background_override: str | None = None
    people: list[FamilyMember] = field(default_factory=list)
    custom_tags: list[str] = field(default_factory=list)


def extract_project_settings(path: Path) -> ProjectSettingsBundle:
    """Read book format, cover specs, family members, and custom tags from any PhotoBook.json (no contents)."""
    target = Path(path).resolve()
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Selected file is not a valid Photobook project JSON.")
    if "book_format" not in data and "pages" not in data and "photos" not in data:
        raise ValueError("Selected JSON file does not look like a PhotoBook.json project.")

    fmt = BookFormat.from_dict(data.get("book_format", {}))
    cov = BookCoverSpec.from_dict(data.get("cover"))

    def _extract_page_style(raw: Any, default_tmpl: str) -> tuple[str, str | None]:
        if isinstance(raw, dict):
            tid = str(raw.get("template_id") or default_tmpl)
            bg = raw.get("background_override")
            return (get_template(tid).id, str(bg) if bg else None)
        return (default_tmpl, None)

    fc_tmpl, fc_bg = _extract_page_style(data.get("front_cover_page"), "single_full")
    sp_tmpl, sp_bg = _extract_page_style(data.get("spine_page"), "story_full")
    bc_tmpl, bc_bg = _extract_page_style(data.get("back_cover_page"), "story_full")

    people = [FamilyMember.from_dict(p) for p in data.get("people", []) if isinstance(p, dict)]
    tags_seen: dict[str, str] = {}
    for t in data.get("custom_tags", []):
        cleaned = str(t).strip()
        if cleaned and cleaned.lower() not in tags_seen:
            tags_seen[cleaned.lower()] = cleaned

    return ProjectSettingsBundle(
        source_name=str(data.get("name") or target.stem),
        source_path=target,
        book_format=fmt,
        cover_binding_type=cov.binding_type,
        cover_spine_width_mm=cov.spine_width_mm,
        cover_background_color=cov.background_color,
        cover_text_color=cov.text_color,
        front_cover_template_id=fc_tmpl,
        front_cover_background_override=fc_bg,
        spine_template_id=sp_tmpl,
        spine_background_override=sp_bg,
        back_cover_template_id=bc_tmpl,
        back_cover_background_override=bc_bg,
        people=people,
        custom_tags=list(tags_seen.values()),
    )


@dataclass
class AlbumProject:
    """Full photobook project stored in PhotoBook.json (relative portable or absolute solo mode)."""

    name: str
    book_format: BookFormat = field(default_factory=BookFormat)
    storage_mode: str = STORAGE_MODE_RELATIVE  # "relative" (Portable) or "absolute" (Solo / This PC Only)
    photos: list[PhotoItem] = field(default_factory=list)
    pages: list[BookPage] = field(default_factory=list)
    front_cover_page: BookPage = field(default_factory=_make_default_front_cover_page)
    spine_page: BookPage = field(default_factory=_make_default_spine_page)
    back_cover_page: BookPage = field(default_factory=_make_default_back_cover_page)
    people: list[FamilyMember] = field(default_factory=list)
    custom_tags: list[str] = field(default_factory=list)
    cover: BookCoverSpec = field(default_factory=BookCoverSpec)
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    # Runtime-only path (never written into JSON so portable folders remain 100% portable!)
    project_file: Path | None = None

    def get_page_by_index(self, page_index: int) -> BookPage | None:
        """Return Front Cover (-1), Spine (-2), Back Cover (-3), or interior BookPage (0..N-1)."""
        if page_index == PAGE_IDX_FRONT_COVER:
            return self.front_cover_page
        if page_index == PAGE_IDX_SPINE:
            return self.spine_page
        if page_index == PAGE_IDX_BACK_COVER:
            return self.back_cover_page
        if 0 <= page_index < len(self.pages):
            return self.pages[page_index]
        return None

    @staticmethod
    def is_cover_page_index(page_index: int) -> bool:
        return page_index in COVER_PAGE_INDICES

    def page_dimensions_mm(self, page_index: int) -> tuple[float, float]:
        """Return physical trim (width_mm, height_mm) for any interior or cover/spine page."""
        fmt = self.book_format
        if page_index == PAGE_IDX_SPINE:
            return (max(3.0, self.cover.spine_width_mm), fmt.page_height_mm)
        return (fmt.page_width_mm, fmt.page_height_mm)

    def page_label(self, page_index: int) -> str:
        if page_index == PAGE_IDX_FRONT_COVER:
            return "Front Cover"
        if page_index == PAGE_IDX_SPINE:
            return f"Spine ({self.cover.spine_width_mm:g} mm)"
        if page_index == PAGE_IDX_BACK_COVER:
            return "Back Cover"
        return f"Page {page_index + 1}"

    def all_book_pages(self) -> list[tuple[int, BookPage]]:
        """Return (page_index, BookPage) for cover/spine pages plus all interior pages."""
        result: list[tuple[int, BookPage]] = [
            (PAGE_IDX_FRONT_COVER, self.front_cover_page),
            (PAGE_IDX_SPINE, self.spine_page),
            (PAGE_IDX_BACK_COVER, self.back_cover_page),
        ]
        for idx, page in enumerate(self.pages):
            result.append((idx, page))
        return result

    def apply_imported_settings(
        self,
        bundle: ProjectSettingsBundle,
        *,
        include_format: bool = True,
        include_cover_settings: bool = True,
        include_people: bool = True,
        include_tags: bool = True,
        apply_cover_templates: bool = False,
    ) -> dict[str, int]:
        """Copy book settings from another project without touching photos, interior pages, or cover contents."""
        stats = {"format": 0, "cover": 0, "people_added": 0, "tags_added": 0}
        if include_format:
            self.book_format = bundle.book_format.clone()
            stats["format"] = 1
        if include_cover_settings:
            self.cover.binding_type = bundle.cover_binding_type
            self.cover.spine_width_mm = bundle.cover_spine_width_mm
            self.cover.background_color = bundle.cover_background_color
            self.cover.text_color = bundle.cover_text_color
            if apply_cover_templates:
                self.front_cover_page.set_template(bundle.front_cover_template_id)
                self.front_cover_page.show_page_number = False
                self.spine_page.set_template(bundle.spine_template_id)
                self.spine_page.show_page_number = False
                self.back_cover_page.set_template(bundle.back_cover_template_id)
                self.back_cover_page.show_page_number = False
            if bundle.front_cover_background_override is not None:
                self.front_cover_page.background_override = bundle.front_cover_background_override
            if bundle.spine_background_override is not None:
                self.spine_page.background_override = bundle.spine_background_override
            if bundle.back_cover_background_override is not None:
                self.back_cover_page.background_override = bundle.back_cover_background_override
            stats["cover"] = 1
        if include_people:
            existing_names = {p.name.strip().lower() for p in self.people if p.name.strip()}
            for person in bundle.people:
                key = person.name.strip().lower()
                if key and key not in existing_names:
                    self.people.append(person.clone())
                    existing_names.add(key)
                    stats["people_added"] += 1
        if include_tags:
            existing_tags = {t.strip().lower() for t in self.all_tags()}
            for tag in bundle.custom_tags:
                cleaned = tag.strip()
                if cleaned and cleaned.lower() not in existing_tags:
                    self.custom_tags.append(cleaned)
                    existing_tags.add(cleaned.lower())
                    stats["tags_added"] += 1
        return stats

    @property
    def is_solo_mode(self) -> bool:
        return self.storage_mode == STORAGE_MODE_ABSOLUTE

    @property
    def storage_mode_label(self) -> str:
        return "This PC Only" if self.is_solo_mode else "Portable"

    @property
    def root_dir(self) -> Path:
        if self.project_file is None:
            return Path.cwd()
        return self.project_file.parent

    def resolve_photo_path(self, rel_path: str) -> Path:
        p = Path(rel_path)
        if p.is_absolute():
            return p
        joined = self.root_dir / p
        if ".." in p.parts:
            return Path(os.path.normpath(str(joined)))
        return joined

    def normalize_photo_key(self, abs_path: Path) -> str:
        """Convert an absolute filesystem path into the canonical stored key for this project's mode."""
        resolved = abs_path.resolve()
        if self.is_solo_mode:
            return resolved.as_posix()
        try:
            return resolved.relative_to(self.root_dir.resolve()).as_posix()
        except ValueError:
            return Path(os.path.relpath(resolved, self.root_dir.resolve())).as_posix()

    def remove_photos(self, paths_to_remove: set[str]) -> int:
        """Remove photos from the project list and clear any page slots referencing them (never deletes on disk)."""
        if not paths_to_remove:
            return 0
        norm_set = {p.replace("\\", "/") for p in paths_to_remove}
        before = len(self.photos)
        self.photos = [p for p in self.photos if p.rel_path not in norm_set]
        removed = before - len(self.photos)
        for _idx, page in self.all_book_pages():
            for slot in page.slots:
                if slot.photo_rel_path in norm_set:
                    slot.photo_rel_path = None
                    slot.caption_override = None
                    slot.show_date = False
                    slot.shown_people_ids = []
                    slot.reset_crop()
        if self.cover.front_photo_rel_path in norm_set:
            self.cover.front_photo_rel_path = None
            self.cover.reset_front_crop()
        if self.cover.back_photo_rel_path in norm_set:
            self.cover.back_photo_rel_path = None
            self.cover.reset_back_crop()
        return removed

    def relink_photo(self, old_path: str, new_abs_path: Path) -> str:
        """Re-point a missing photo (and all book slots referencing it) to new_abs_path, preserving all metadata."""
        old_norm = old_path.replace("\\", "/")
        new_key = self.normalize_photo_key(new_abs_path)
        file_size, quick_hash = compute_file_fingerprint(new_abs_path)

        existing_target = self.photo_by_path(new_key) if new_key != old_norm else None
        old_photo = self.photo_by_path(old_norm)

        if old_photo is not None:
            if existing_target is not None:
                # Merge metadata into already-tracked entry and remove duplicate old entry
                for tag in old_photo.tags:
                    existing_target.add_tag(tag)
                if old_photo.caption and not existing_target.caption:
                    existing_target.caption = old_photo.caption
                if file_size > 0:
                    existing_target.file_size = file_size
                if quick_hash:
                    existing_target.quick_hash = quick_hash
                self.photos = [p for p in self.photos if p.rel_path != old_norm]
            else:
                old_photo.rel_path = new_key
                if file_size > 0:
                    old_photo.file_size = file_size
                if quick_hash:
                    old_photo.quick_hash = quick_hash
                if old_photo.width == 0 or old_photo.height == 0:
                    taken, w, h = extract_image_metadata(new_abs_path)
                    if not old_photo.taken_at:
                        old_photo.taken_at = taken
                    old_photo.width = w
                    old_photo.height = h

        for _idx, page in self.all_book_pages():
            for slot in page.slots:
                if slot.photo_rel_path == old_norm:
                    slot.photo_rel_path = new_key
        if self.cover.front_photo_rel_path == old_norm:
            self.cover.front_photo_rel_path = new_key
        if self.cover.back_photo_rel_path == old_norm:
            self.cover.back_photo_rel_path = new_key

        self.photos.sort(key=lambda p: (p.effective_date or "9999-99-99", p.rel_path.lower()))
        return new_key

    def add_external_files(self, paths: list[Path], *, recursive: bool = True) -> tuple[list[PhotoItem], int]:
        """
        Add external image files/folders into the project (filtering only supported images).
        - Solo mode: links files in place via absolute paths (never copies).
        - Collaborative mode: safely copies external images into project root_dir and stores relative paths.
        Original source files are never modified or deleted.
        """
        expanded: list[Path] = []
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                iterator = p.rglob("*") if recursive else p.glob("*")
                for child in iterator:
                    if not child.is_file():
                        continue
                    try:
                        rel_parts = child.relative_to(p).parts
                    except ValueError:
                        rel_parts = child.parts
                    if any(part.startswith(".") for part in rel_parts):
                        continue
                    if child.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                        expanded.append(child.resolve())
            elif p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                expanded.append(p.resolve())

        seen_keys: set[str] = set()
        new_items: list[PhotoItem] = []
        linked_items: list[PhotoItem] = []

        for abs_path in expanded:
            target_path = (
                abs_path
                if self.is_solo_mode
                else copy_photo_into_project_folder(abs_path, self.root_dir)
            )
            key = self.normalize_photo_key(target_path)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            existing = self.photo_by_path(key)
            if existing is not None:
                linked_items.append(existing)
                continue
            taken_at, width, height = extract_image_metadata(target_path)
            file_size, quick_hash = compute_file_fingerprint(target_path)
            item = PhotoItem(
                rel_path=key,
                taken_at=taken_at,
                width=width,
                height=height,
                file_size=file_size,
                quick_hash=quick_hash,
            )
            new_items.append(item)
            linked_items.append(item)

        added = self.merge_scanned_photos(new_items)
        return linked_items, added

    def is_photo_missing(self, rel_path: str) -> bool:
        return not self.resolve_photo_path(rel_path).is_file()

    def missing_photos(self) -> list[PhotoItem]:
        """Return all tracked PhotoItems whose source image file is currently missing on disk."""
        return [p for p in self.photos if self.is_photo_missing(p.rel_path)]

    def missing_placed_photos(self) -> list[tuple[int, int, str]]:
        """Return (page_index, slot_index, rel_path) for placed slots whose source photo is missing."""
        missing: list[tuple[int, int, str]] = []
        for page_idx, page in self.all_book_pages():
            for slot_idx, slot in enumerate(page.slots):
                if slot.photo_rel_path and self.is_photo_missing(slot.photo_rel_path):
                    missing.append((page_idx, slot_idx, slot.photo_rel_path))
        return missing

    def remove_missing_photos(self) -> int:
        """Remove entries for deleted/missing source files and clear slots referencing them."""
        missing_paths = {p.rel_path for p in self.missing_photos()}
        if not missing_paths:
            # Also check for orphaned slot references not in self.photos
            for _idx, page in self.all_book_pages():
                for slot in page.slots:
                    if slot.photo_rel_path and self.is_photo_missing(slot.photo_rel_path):
                        missing_paths.add(slot.photo_rel_path)
        if not missing_paths:
            return 0
        self.photos = [p for p in self.photos if p.rel_path not in missing_paths]
        for _idx, page in self.all_book_pages():
            for slot in page.slots:
                if slot.photo_rel_path in missing_paths:
                    slot.photo_rel_path = None
                    slot.caption_override = None
                    slot.reset_crop()
        if self.cover.front_photo_rel_path in missing_paths:
            self.cover.front_photo_rel_path = None
            self.cover.reset_front_crop()
        if self.cover.back_photo_rel_path in missing_paths:
            self.cover.back_photo_rel_path = None
            self.cover.reset_back_crop()
        return len(missing_paths)

    def photo_by_path(self, rel_path: str | None) -> PhotoItem | None:
        if not rel_path:
            return None
        norm = rel_path.replace("\\", "/")
        for photo in self.photos:
            if photo.rel_path == norm:
                return photo
        return None

    def person_by_id(self, person_id: str) -> FamilyMember | None:
        for person in self.people:
            if person.id == person_id:
                return person
        return None

    def format_people_ages_line(self, person_ids: list[str], photo_date_iso: str) -> str:
        """Return '<Name 1>: <Age>, <Name 2>: <Age>' in project people order for checked IDs."""
        if not person_ids or not photo_date_iso:
            return ""
        wanted = set(person_ids)
        parts: list[str] = []
        for person in self.people:
            if person.id not in wanted or not person.name.strip():
                continue
            age = person.age_on(photo_date_iso)
            if age:
                parts.append(f"{person.name.strip()}: {age}")
        return ", ".join(parts)

    def all_tags(self) -> list[str]:
        """Return deduplicated sorted list of all tags in the project."""
        seen: dict[str, str] = {}
        for t in self.custom_tags:
            cleaned = t.strip()
            if cleaned and cleaned.lower() not in seen:
                seen[cleaned.lower()] = cleaned
        for photo in self.photos:
            for t in photo.tags:
                cleaned = t.strip()
                if cleaned and cleaned.lower() not in seen:
                    seen[cleaned.lower()] = cleaned
        return sorted(seen.values(), key=lambda s: s.lower())

    def register_tag(self, tag: str) -> str:
        cleaned = tag.strip()
        if not cleaned:
            return ""
        for existing in self.all_tags():
            if existing.lower() == cleaned.lower():
                return existing
        self.custom_tags.append(cleaned)
        return cleaned

    def sorted_photos(
        self,
        *,
        included_only: bool = False,
        excluded_only: bool = False,
        tag_filter: str | None = None,
        untagged_only: bool = False,
        search_text: str = "",
    ) -> list[PhotoItem]:
        """Return photos strictly ordered chronologically (oldest first, then rel_path)."""
        result: list[PhotoItem] = []
        needle = search_text.strip().lower()
        for photo in self.photos:
            if included_only and not photo.included:
                continue
            if excluded_only and photo.included:
                continue
            if untagged_only and photo.tags:
                continue
            if tag_filter and not photo.has_tag(tag_filter):
                continue
            if needle:
                hay = f"{photo.rel_path} {rich_text_to_plain(photo.caption)} {' '.join(photo.tags)}".lower()
                if needle not in hay:
                    continue
            result.append(photo)
        result.sort(key=lambda p: (p.effective_date or "9999-99-99", p.rel_path.lower()))
        return result

    def photo_usage_counts(self) -> dict[str, int]:
        """Count how many times each photo appears across cover, spine, and interior pages."""
        counts: dict[str, int] = {}
        for _idx, page in self.all_book_pages():
            for slot in page.slots:
                if slot.photo_rel_path:
                    counts[slot.photo_rel_path] = counts.get(slot.photo_rel_path, 0) + 1
        return counts

    def add_page(self, template_id: str = "grid_2x2", title: str = "", index: int | None = None) -> BookPage:
        tmpl = get_template(template_id)
        page = BookPage(
            template_id=tmpl.id,
            title=title,
            show_title=not tmpl.hide_page_title_by_default,
            show_page_number=not tmpl.hide_page_number_by_default,
        )
        page.ensure_slot_count()
        if index is None or index >= len(self.pages):
            self.pages.append(page)
        else:
            self.pages.insert(max(0, index), page)
        return page

    def discover_new_image_files(self, recursive: bool = True) -> list[tuple[str, Path]]:
        """Fast filesystem walk returning (rel_posix, abs_path) for image files not yet in project."""
        root = self.root_dir
        if not root.exists():
            return []
        existing = {p.rel_path for p in self.photos}
        iterator = root.rglob("*") if recursive else root.glob("*")
        candidates: list[tuple[str, Path]] = []
        for path in iterator:
            if not path.is_file():
                continue
            rel_parts = path.relative_to(root).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            if path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                rel_posix = path.relative_to(root).as_posix()
                if rel_posix not in existing:
                    candidates.append((rel_posix, path))
        candidates.sort(key=lambda pair: pair[0].lower())
        return candidates

    def merge_scanned_photos(self, items: list[PhotoItem]) -> int:
        """Merge newly scanned PhotoItems into the project, deduplicating by rel_path."""
        if not items:
            return 0
        existing = {p.rel_path for p in self.photos}
        added = 0
        for item in items:
            if item.rel_path not in existing:
                self.photos.append(item)
                existing.add(item.rel_path)
                added += 1
        if added > 0:
            self.photos.sort(key=lambda p: (p.effective_date or "9999-99-99", p.rel_path.lower()))
        return added

    def scan_folder(self, recursive: bool = True) -> int:
        """Scan project root folder for images and add any new ones with relative paths."""
        candidates = self.discover_new_image_files(recursive=recursive)
        new_items: list[PhotoItem] = []
        for rel_posix, abs_path in candidates:
            taken_at, width, height = extract_image_metadata(abs_path)
            file_size, quick_hash = compute_file_fingerprint(abs_path)
            new_items.append(
                PhotoItem(
                    rel_path=rel_posix,
                    taken_at=taken_at,
                    width=width,
                    height=height,
                    file_size=file_size,
                    quick_hash=quick_hash,
                )
            )
        return self.merge_scanned_photos(new_items)

    def snapshot_dict(self) -> dict[str, Any]:
        """Serialize full project state for JSON persistence or undo/redo snapshots."""
        return {
            "schema_version": ALBUM_SCHEMA_VERSION,
            "storage_mode": self.storage_mode,
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "book_format": self.book_format.to_dict(),
            "cover": self.cover.to_dict(),
            "front_cover_page": self.front_cover_page.to_dict(),
            "spine_page": self.spine_page.to_dict(),
            "back_cover_page": self.back_cover_page.to_dict(),
            "people": [p.to_dict() for p in self.people],
            "custom_tags": list(self.custom_tags),
            "photos": [p.to_dict() for p in self.photos],
            "pages": [pg.to_dict() for pg in self.pages],
        }

    def restore_from_snapshot(self, data: dict[str, Any]) -> None:
        self.storage_mode = str(data.get("storage_mode", self.storage_mode))
        if self.storage_mode not in (STORAGE_MODE_RELATIVE, STORAGE_MODE_ABSOLUTE):
            self.storage_mode = STORAGE_MODE_RELATIVE
        self.name = str(data.get("name", self.name))
        self.created_at = str(data.get("created_at", self.created_at))
        self.updated_at = str(data.get("updated_at", _now_iso()))
        self.book_format = BookFormat.from_dict(data.get("book_format", {}))
        self.cover = BookCoverSpec.from_dict(data.get("cover"))
        if isinstance(data.get("front_cover_page"), dict):
            self.front_cover_page = BookPage.from_dict(data["front_cover_page"])
            self.spine_page = (
                BookPage.from_dict(data["spine_page"])
                if isinstance(data.get("spine_page"), dict)
                else _make_default_spine_page(self.name)
            )
            self.back_cover_page = (
                BookPage.from_dict(data["back_cover_page"])
                if isinstance(data.get("back_cover_page"), dict)
                else _make_default_back_cover_page()
            )
        else:
            self.front_cover_page, self.spine_page, self.back_cover_page = _migrate_legacy_cover_to_pages(
                self.cover, self.name
            )
        self.people = [FamilyMember.from_dict(p) for p in data.get("people", [])]
        self.custom_tags = [str(t) for t in data.get("custom_tags", [])]
        self.photos = [PhotoItem.from_dict(p) for p in data.get("photos", [])]
        self.pages = [BookPage.from_dict(pg) for pg in data.get("pages", [])]
        if not self.pages:
            self.add_page("single_full", title=self.name)

    def save(self, path: Path | None = None) -> Path:
        target = Path(path) if path is not None else self.project_file
        if target is None:
            raise ValueError("AlbumProject has no project_file set.")
        target = target.resolve()
        if target.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS or target.suffix.lower() != ".json":
            raise ValueError(f"Refusing to overwrite non-JSON file: {target}")
        self.project_file = target
        self.updated_at = _now_iso()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.snapshot_dict(), indent=2, ensure_ascii=False) + "\n"
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)
        return target

    @classmethod
    def load(cls, path: Path) -> AlbumProject:
        target = Path(path).resolve()
        data = json.loads(target.read_text(encoding="utf-8"))
        mode = str(data.get("storage_mode", STORAGE_MODE_RELATIVE))
        if mode not in (STORAGE_MODE_RELATIVE, STORAGE_MODE_ABSOLUTE):
            mode = STORAGE_MODE_RELATIVE
        proj_name = str(data.get("name", target.parent.name or "Untitled Photobook"))
        cover_spec = BookCoverSpec.from_dict(data.get("cover"))
        if isinstance(data.get("front_cover_page"), dict):
            front_pg = BookPage.from_dict(data["front_cover_page"])
            spine_pg = (
                BookPage.from_dict(data["spine_page"])
                if isinstance(data.get("spine_page"), dict)
                else _make_default_spine_page(proj_name)
            )
            back_pg = (
                BookPage.from_dict(data["back_cover_page"])
                if isinstance(data.get("back_cover_page"), dict)
                else _make_default_back_cover_page()
            )
        else:
            front_pg, spine_pg, back_pg = _migrate_legacy_cover_to_pages(cover_spec, proj_name)
        project = cls(
            name=proj_name,
            book_format=BookFormat.from_dict(data.get("book_format", {})),
            cover=cover_spec,
            front_cover_page=front_pg,
            spine_page=spine_pg,
            back_cover_page=back_pg,
            storage_mode=mode,
            photos=[PhotoItem.from_dict(p) for p in data.get("photos", [])],
            pages=[BookPage.from_dict(pg) for pg in data.get("pages", [])],
            people=[FamilyMember.from_dict(p) for p in data.get("people", [])],
            custom_tags=[str(t) for t in data.get("custom_tags", [])],
            created_at=str(data.get("created_at", _now_iso())),
            updated_at=str(data.get("updated_at", _now_iso())),
            project_file=target,
        )
        if not project.pages:
            project.add_page("single_full", title=project.name)
        return project

    @classmethod
    def create_new(
        cls,
        folder: Path,
        name: str,
        book_format: BookFormat,
        filename: str = DEFAULT_PROJECT_FILENAME,
        *,
        storage_mode: str = STORAGE_MODE_RELATIVE,
        people: list[FamilyMember] | None = None,
        scan_now: bool = True,
    ) -> AlbumProject:
        folder = Path(folder).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        project_file = folder / filename
        proj_name = name.strip() or folder.name or "Untitled Photobook"
        project = cls(
            name=proj_name,
            book_format=book_format.clone(),
            storage_mode=storage_mode,
            front_cover_page=_make_default_front_cover_page(proj_name),
            spine_page=_make_default_spine_page(proj_name),
            back_cover_page=_make_default_back_cover_page(),
            people=[p.clone() for p in (people or [])],
            project_file=project_file,
        )
        project.add_page("single_full", title=project.name)
        if scan_now and storage_mode == STORAGE_MODE_RELATIVE:
            project.scan_folder(recursive=True)
        project.save()
        return project

    @classmethod
    def create_new_solo(
        cls,
        project_file: Path,
        name: str,
        book_format: BookFormat,
        *,
        people: list[FamilyMember] | None = None,
    ) -> AlbumProject:
        """Create a Solo (This PC Only / absolute paths) project saved at any .json path."""
        target = Path(project_file).resolve()
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        return cls.create_new(
            target.parent,
            name=name,
            book_format=book_format,
            filename=target.name,
            storage_mode=STORAGE_MODE_ABSOLUTE,
            people=people,
            scan_now=False,
        )
