"""Page layout templates for consistent, fast photobook assembly."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SlotSpec:
    """Normalized slot coordinates inside the page content area [0.0, 1.0]."""

    x0: float
    y0: float
    x1: float
    y1: float
    kind: str = "photo"  # "photo" or "text"
    valign: str = "center"  # "top", "center", or "bottom" (used by text slots)

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


@dataclass(frozen=True)
class PageTemplate:
    id: str
    name: str
    description: str
    slots: tuple[SlotSpec, ...]
    full_bleed: bool = False
    inset_fraction: float = 0.0  # Extra proportional inset inside content area
    hide_page_number_by_default: bool = False
    hide_page_title_by_default: bool = False
    category: str = "Photos"  # "Photos" or "Story & Titles"

    @property
    def slot_count(self) -> int:
        return len(self.slots)

    @property
    def has_text_slots(self) -> bool:
        return any(s.kind == "text" for s in self.slots)


PAGE_TEMPLATES: tuple[PageTemplate, ...] = (
    PageTemplate(
        id="single_full",
        name="Single Full",
        description="One large feature photograph filling the page (enable No Padding for full bleed)",
        slots=(SlotSpec(0.0, 0.0, 1.0, 1.0),),
    ),
    PageTemplate(
        id="two_side_by_side",
        name="Two Side-by-Side",
        description="Two equal photographs arranged side by side",
        slots=(
            SlotSpec(0.0, 0.0, 0.5, 1.0),
            SlotSpec(0.5, 0.0, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="two_stacked",
        name="Two Stacked",
        description="Two wide photographs stacked vertically",
        slots=(
            SlotSpec(0.0, 0.0, 1.0, 0.5),
            SlotSpec(0.0, 0.5, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="feature_left_two_right",
        name="Feature Left + 2",
        description="One large portrait feature on the left and two stacked on the right",
        slots=(
            SlotSpec(0.0, 0.0, 0.6, 1.0),
            SlotSpec(0.6, 0.0, 1.0, 0.5),
            SlotSpec(0.6, 0.5, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="feature_right_two_left",
        name="Feature Right + 2",
        description="Two stacked photographs on the left and one large feature on the right",
        slots=(
            SlotSpec(0.0, 0.0, 0.4, 0.5),
            SlotSpec(0.0, 0.5, 0.4, 1.0),
            SlotSpec(0.4, 0.0, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="hero_top_two_bottom",
        name="Hero Top + 2",
        description="Wide hero photograph across the top with two below",
        slots=(
            SlotSpec(0.0, 0.0, 1.0, 0.58),
            SlotSpec(0.0, 0.58, 0.5, 1.0),
            SlotSpec(0.5, 0.58, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="three_columns",
        name="Three Columns",
        description="Three vertical photographs side by side",
        slots=(
            SlotSpec(0.0, 0.0, 1.0 / 3.0, 1.0),
            SlotSpec(1.0 / 3.0, 0.0, 2.0 / 3.0, 1.0),
            SlotSpec(2.0 / 3.0, 0.0, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="grid_2x2",
        name="2×2 Grid",
        description="Classic four-photo balanced grid",
        slots=(
            SlotSpec(0.0, 0.0, 0.5, 0.5),
            SlotSpec(0.5, 0.0, 1.0, 0.5),
            SlotSpec(0.0, 0.5, 0.5, 1.0),
            SlotSpec(0.5, 0.5, 1.0, 1.0),
        ),
    ),
    PageTemplate(
        id="grid_3x2",
        name="3×2 Grid (6)",
        description="Six photographs in a clean two-row gallery grid",
        slots=(
            SlotSpec(0.0, 0.0, 1.0 / 3.0, 0.5),
            SlotSpec(1.0 / 3.0, 0.0, 2.0 / 3.0, 0.5),
            SlotSpec(2.0 / 3.0, 0.0, 1.0, 0.5),
            SlotSpec(0.0, 0.5, 1.0 / 3.0, 1.0),
            SlotSpec(1.0 / 3.0, 0.5, 2.0 / 3.0, 1.0),
            SlotSpec(2.0 / 3.0, 0.5, 1.0, 1.0),
        ),
    ),
    # Story & Title Page Templates
    PageTemplate(
        id="title_page",
        name="Title Page",
        description="Classic opening book title page with centered title, divider rule, and subtitle (no page number)",
        slots=(SlotSpec(0.0, 0.0, 1.0, 1.0, kind="text", valign="center"),),
        inset_fraction=0.08,
        hide_page_number_by_default=True,
        hide_page_title_by_default=True,
        category="Story & Titles",
    ),
    PageTemplate(
        id="blank_page",
        name="Blank Page",
        description="Clean unnumbered blank page (ideal for Page 2 behind a Title Page or signature padding)",
        slots=(),
        hide_page_number_by_default=True,
        hide_page_title_by_default=True,
        category="Story & Titles",
    ),
    PageTemplate(
        id="story_full",
        name="Story Page",
        description="Full-page story layout for writing memories to accompany adjacent photo pages",
        slots=(SlotSpec(0.0, 0.0, 1.0, 1.0, kind="text", valign="center"),),
        inset_fraction=0.04,
        category="Story & Titles",
    ),
    PageTemplate(
        id="chapter_title",
        name="Chapter Title",
        description="Centered chapter or section divider with title and introduction text (no page number)",
        slots=(SlotSpec(0.0, 0.0, 1.0, 1.0, kind="text", valign="center"),),
        inset_fraction=0.08,
        hide_page_number_by_default=True,
        hide_page_title_by_default=True,
        category="Story & Titles",
    ),
    PageTemplate(
        id="story_left_photo_right",
        name="Story + Photo",
        description="Story text column on the left paired with a feature photograph on the right",
        slots=(
            SlotSpec(0.0, 0.0, 0.44, 1.0, kind="text", valign="center"),
            SlotSpec(0.44, 0.0, 1.0, 1.0, kind="photo"),
        ),
        category="Story & Titles",
    ),
    PageTemplate(
        id="photo_left_story_right",
        name="Photo + Story",
        description="Feature photograph on the left paired with a story text column on the right",
        slots=(
            SlotSpec(0.0, 0.0, 0.56, 1.0, kind="photo"),
            SlotSpec(0.56, 0.0, 1.0, 1.0, kind="text", valign="center"),
        ),
        category="Story & Titles",
    ),
    PageTemplate(
        id="story_top_two_photos",
        name="Story + 2 Photos",
        description="Story narrative across the top with two photographs side by side below",
        slots=(
            SlotSpec(0.0, 0.0, 1.0, 0.36, kind="text", valign="center"),
            SlotSpec(0.0, 0.36, 0.5, 1.0, kind="photo"),
            SlotSpec(0.5, 0.36, 1.0, 1.0, kind="photo"),
        ),
        category="Story & Titles",
    ),
)

_TEMPLATE_BY_ID: dict[str, PageTemplate] = {t.id: t for t in PAGE_TEMPLATES}


_LEGACY_TEMPLATE_ALIASES: dict[str, str] = {
    "full_bleed": "single_full",
    "single_classic": "single_full",
    "single_framed": "single_full",
}


def get_template(template_id: str) -> PageTemplate:
    resolved = _LEGACY_TEMPLATE_ALIASES.get(template_id, template_id)
    return _TEMPLATE_BY_ID.get(resolved, PAGE_TEMPLATES[0])


def compute_slot_rect(
    content_x: float,
    content_y: float,
    content_w: float,
    content_h: float,
    slot: SlotSpec,
    gutter: float,
    inset_fraction: float = 0.0,
) -> tuple[float, float, float, float]:
    """Compute exact (x, y, w, h) for a slot inside content rect with exact interior gutters."""
    if inset_fraction > 0.0:
        dx = content_w * inset_fraction
        dy = content_h * inset_fraction
        content_x += dx
        content_y += dy
        content_w = max(1.0, content_w - 2.0 * dx)
        content_h = max(1.0, content_h - 2.0 * dy)

    half_g = gutter * 0.5
    eps = 1e-4

    left = content_x + slot.x0 * content_w + (half_g if slot.x0 > eps else 0.0)
    right = content_x + slot.x1 * content_w - (half_g if slot.x1 < 1.0 - eps else 0.0)
    top = content_y + slot.y0 * content_h + (half_g if slot.y0 > eps else 0.0)
    bottom = content_y + slot.y1 * content_h - (half_g if slot.y1 < 1.0 - eps else 0.0)

    return (left, top, max(1.0, right - left), max(1.0, bottom - top))
