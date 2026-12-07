"""Unit tests for data models, relative path portability, EXIF dates, formats, and templates."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from photobook.models import (
    COMMON_PAGE_SIZES,
    DEFAULT_PROJECT_FILENAME,
    PAGE_TEMPLATES,
    AlbumProject,
    BookFormat,
    FamilyMember,
    RecentProjectsStore,
    builtin_formats,
    calculate_age_label,
    format_dimensions,
    get_template,
    inches_to_mm,
    load_format_file,
    mm_to_inches,
    save_format_file,
)
from photobook.models.templates import compute_slot_rect


def _make_jpeg_with_exif(path: Path, color: tuple[int, int, int], size: tuple[int, int], exif_date: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    exif = img.getexif()
    if exif_date:
        exif[306] = exif_date  # DateTime
        exif[36867] = exif_date  # DateTimeOriginal
    img.save(path, format="JPEG", exif=exif)


class TestModels(unittest.TestCase):
    def test_page_sizes_metric_and_imperial(self) -> None:
        self.assertGreaterEqual(len(COMMON_PAGE_SIZES), 8)
        for preset in COMMON_PAGE_SIZES:
            label = preset.display_label
            self.assertIn("mm", label)
            self.assertIn("in", label)
            self.assertAlmostEqual(inches_to_mm(mm_to_inches(preset.width_mm)), preset.width_mm, places=3)
        self.assertIn("254 × 254 mm", format_dimensions(254.0, 254.0))
        self.assertIn("10.0 × 10.0 in", format_dimensions(254.0, 254.0))

    def test_book_format_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fmt = builtin_formats()[1].clone()
            fmt.name = "Family Heirloom"
            fmt.photo_spacing_mm = 7.5
            fmt.title_font_size_pt = 22.0
            out = Path(td) / "heirloom.json"
            save_format_file(fmt, out)
            loaded = load_format_file(out)
            self.assertEqual(loaded.name, "Family Heirloom")
            self.assertEqual(loaded.photo_spacing_mm, 7.5)
            self.assertEqual(loaded.title_font_size_pt, 22.0)
            self.assertEqual(loaded.page_width_mm, fmt.page_width_mm)

    def test_templates_count_and_exact_gutters(self) -> None:
        photo_tmpls = [t for t in PAGE_TEMPLATES if t.category == "Photos"]
        story_tmpls = [t for t in PAGE_TEMPLATES if t.category == "Story & Titles"]
        self.assertGreaterEqual(len(photo_tmpls), 5)
        self.assertLessEqual(len(photo_tmpls), 12)
        self.assertGreaterEqual(len(story_tmpls), 4)
        self.assertNotIn("full_bleed", {t.id for t in PAGE_TEMPLATES})
        self.assertNotIn("single_classic", {t.id for t in PAGE_TEMPLATES})
        self.assertEqual(get_template("full_bleed").id, "single_full")
        self.assertEqual(get_template("single_classic").id, "single_full")
        grid = get_template("grid_2x2")
        self.assertEqual(grid.slot_count, 4)
        gutter = 10.0
        r0 = compute_slot_rect(0, 0, 200, 200, grid.slots[0], gutter)
        r1 = compute_slot_rect(0, 0, 200, 200, grid.slots[1], gutter)
        # Gap between slot 0 right edge and slot 1 left edge must be exactly gutter
        self.assertAlmostEqual(r1[0] - (r0[0] + r0[2]), gutter, places=4)
        # Outer edges flush with content area
        self.assertAlmostEqual(r0[0], 0.0, places=4)
        self.assertAlmostEqual(r1[0] + r1[2], 200.0, places=4)

    def test_family_ages_calculation_and_story_persistence(self) -> None:
        # Calendar age edge cases (years + months under 5; whole years only from 5 onwards)
        self.assertEqual(calculate_age_label("2022-03-15", "2026-06-20T10:00:00"), "4 yrs 3 mos")
        self.assertEqual(calculate_age_label("2022-03-15", "2026-06-10T10:00:00"), "4 yrs 2 mos")
        self.assertEqual(calculate_age_label("2021-03-15", "2026-03-14T10:00:00"), "4 yrs 11 mos")
        self.assertEqual(calculate_age_label("2021-03-15", "2026-03-15T10:00:00"), "5 yrs")
        self.assertEqual(calculate_age_label("2021-03-15", "2026-08-20T10:00:00"), "5 yrs")
        self.assertEqual(calculate_age_label("1991-01-10", "2026-08-20T10:00:00"), "35 yrs")
        self.assertEqual(calculate_age_label("2025-10-10", "2026-04-12T08:00:00"), "6 mos")
        self.assertEqual(calculate_age_label("2025-05-01", "2026-05-01T12:00:00"), "1 yr")
        self.assertEqual(calculate_age_label("2026-01-01", "2026-01-01T09:00:00"), "Newborn")
        self.assertEqual(calculate_age_label("2026-01-01", "2026-01-15T09:00:00"), "14 days")
        self.assertIsNone(calculate_age_label("2026-05-01", "2026-04-30T09:00:00"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "fam_album"
            _make_jpeg_with_exif(root / "pic.jpg", (80, 130, 180), (1200, 800), "2026:07:20 11:00:00")
            emma = FamilyMember(name="Emma", birthdate="2022-03-15")
            noah = FamilyMember(name="Noah", birthdate="2024-11-10")
            biscuit = FamilyMember(name="Biscuit", birthdate="2020-07-20")
            self.assertNotIn("kind", biscuit.to_dict())
            # Backwards compatibility: legacy JSON containing 'kind' still loads cleanly
            legacy = FamilyMember.from_dict({"name": "Old", "birthdate": "2020-01-01", "kind": "Pet"})
            self.assertEqual(legacy.name, "Old")

            proj = AlbumProject.create_new(root, "Family Story", BookFormat(), people=[emma, noah, biscuit])
            # Page 1: Story page
            p0 = proj.pages[0]
            p0.set_template("story_full")
            p0.title = "Summer Holiday"
            p0.slots[0].text_heading = "A week by the river"
            p0.slots[0].text_body = "We packed the tent early in the morning.\n\nEveryone jumped straight into the water."
            p0.slots[0].text_align = "left"

            # Page 2: Photo page with Emma & Biscuit ages shown
            p1 = proj.add_page("single_classic", title="River Fun")
            p1.slots[0].photo_rel_path = "pic.jpg"
            p1.slots[0].shown_people_ids = [emma.id, biscuit.id]
            proj.save()

            reloaded = AlbumProject.load(root / DEFAULT_PROJECT_FILENAME)
            self.assertEqual(len(reloaded.people), 3)
            self.assertEqual(reloaded.pages[0].slots[0].text_heading, "A week by the river")
            self.assertIn("packed the tent", reloaded.pages[0].slots[0].text_body)
            ages_line = reloaded.format_people_ages_line(
                reloaded.pages[1].slots[0].shown_people_ids,
                reloaded.photos[0].effective_date,
            )
            self.assertEqual(ages_line, "Emma: 4 yrs 4 mos, Biscuit: 6 yrs")

            # Switching story_full -> story_left_photo_right preserves story text
            reloaded.pages[0].set_template("story_left_photo_right")
            self.assertEqual(reloaded.pages[0].slots[0].text_heading, "A week by the river")
            self.assertIsNone(reloaded.pages[0].slots[1].photo_rel_path)

    def test_album_relative_paths_and_folder_portability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "computer_a" / "yearbook_2026"
            _make_jpeg_with_exif(src_dir / "farm" / "b_later.jpg", (80, 140, 60), (800, 600), "2026:06:15 14:30:00")
            _make_jpeg_with_exif(src_dir / "family" / "a_earlier.jpg", (180, 90, 70), (600, 800), "2026:01:08 09:15:00")
            _make_jpeg_with_exif(src_dir / "work" / "c_latest.jpg", (60, 90, 180), (900, 600), "2026:11:20 17:45:00")

            project = AlbumProject.create_new(src_dir, "2026 Yearbook", BookFormat())
            self.assertEqual(len(project.photos), 3)

            # Verify chronological order (oldest first!)
            ordered = project.sorted_photos()
            self.assertEqual(
                [p.rel_path for p in ordered],
                ["family/a_earlier.jpg", "farm/b_later.jpg", "work/c_latest.jpg"],
            )

            # Tag, caption, exclude, place on page
            ordered[0].add_tag("family")
            ordered[0].caption = "Winter morning together"
            ordered[1].add_tag("farm")
            ordered[2].add_tag("work")
            ordered[2].included = False

            page = project.pages[0]
            page.set_template("two_side_by_side")
            page.title = "Chapter 1"
            page.slots[0].photo_rel_path = ordered[0].rel_path
            page.slots[0].zoom = 1.5
            page.slots[0].pan_x = -0.35
            page.slots[1].photo_rel_path = ordered[1].rel_path
            page.slots[1].show_caption = False
            project.save()

            # Ensure PhotoBook.json is used and contains ZERO absolute paths!
            project_json = src_dir / DEFAULT_PROJECT_FILENAME
            self.assertEqual(DEFAULT_PROJECT_FILENAME, "PhotoBook.json")
            self.assertTrue(project_json.is_file())
            raw_text = project_json.read_text(encoding="utf-8")
            self.assertNotIn(str(src_dir), raw_text)
            raw_json = json.loads(raw_text)
            self.assertEqual(raw_json["photos"][0]["rel_path"], "family/a_earlier.jpg")

            # Simulate husband/wife copying folder to a completely different path on another computer!
            dst_dir = Path(td) / "computer_b" / "shared_album"
            shutil.move(str(src_dir), str(dst_dir))

            reopened = AlbumProject.load(dst_dir / DEFAULT_PROJECT_FILENAME)
            self.assertEqual(reopened.name, "2026 Yearbook")
            for photo in reopened.photos:
                self.assertTrue(reopened.resolve_photo_path(photo.rel_path).is_file())
            self.assertEqual(reopened.photo_usage_counts(), {"family/a_earlier.jpg": 1, "farm/b_later.jpg": 1})
            self.assertEqual(reopened.pages[0].slots[0].zoom, 1.5)
            self.assertEqual(reopened.pages[0].slots[0].pan_x, -0.35)
            self.assertFalse(reopened.pages[0].slots[1].show_caption)

            # Swap slots & verify
            self.assertTrue(reopened.pages[0].swap_slots(0, 1))
            self.assertEqual(reopened.pages[0].slots[0].photo_rel_path, "farm/b_later.jpg")
            self.assertEqual(reopened.pages[0].slots[1].photo_rel_path, "family/a_earlier.jpg")

            # Recent projects store
            recent_store = RecentProjectsStore(Path(td) / "recent.json")
            recent_store.record_project(reopened)
            entries = recent_store.list_entries()
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].name, "2026 Yearbook")
            self.assertTrue(entries[0].exists)

    def test_source_images_never_overwritten_and_missing_file_handling(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "photos"
            p1 = root / "img1.jpg"
            p2 = root / "img2.jpg"
            _make_jpeg_with_exif(p1, (100, 140, 180), (800, 600), "2026:02:01 10:00:00")
            _make_jpeg_with_exif(p2, (180, 100, 120), (800, 600), "2026:02:02 10:00:00")

            hash1_before = hashlib.sha256(p1.read_bytes()).hexdigest()
            hash2_before = hashlib.sha256(p2.read_bytes()).hexdigest()

            proj = AlbumProject.create_new(root, "Safety Check", BookFormat())
            proj.pages[0].set_template("two_side_by_side")
            proj.pages[0].slots[0].photo_rel_path = "img1.jpg"
            proj.pages[0].slots[1].photo_rel_path = "img2.jpg"
            proj.save()

            # Write-protection guards must refuse to overwrite image files
            with self.assertRaises(ValueError):
                proj.save(p1)
            with self.assertRaises(ValueError):
                save_format_file(proj.book_format, p1)

            self.assertEqual(hashlib.sha256(p1.read_bytes()).hexdigest(), hash1_before)
            self.assertEqual(hashlib.sha256(p2.read_bytes()).hexdigest(), hash2_before)

            # Simulate deleting a source photo on disk
            backup_bytes = p2.read_bytes()
            p2.unlink()
            self.assertTrue(proj.is_photo_missing("img2.jpg"))
            self.assertEqual([p.rel_path for p in proj.missing_photos()], ["img2.jpg"])
            self.assertEqual(proj.missing_placed_photos(), [(0, 1, "img2.jpg")])

            # If restored on disk, metadata & slot recover seamlessly
            p2.write_bytes(backup_bytes)
            self.assertFalse(proj.is_photo_missing("img2.jpg"))
            self.assertEqual(proj.missing_photos(), [])

            # If permanently deleted and user chooses cleanup, references are cleared cleanly
            p2.unlink()
            removed = proj.remove_missing_photos()
            self.assertEqual(removed, 1)
            self.assertEqual([p.rel_path for p in proj.photos], ["img1.jpg"])
            self.assertIsNone(proj.pages[0].slots[1].photo_rel_path)


if __name__ == "__main__":
    unittest.main()
