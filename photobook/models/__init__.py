"""Data models for photobook projects, formats, layouts, and recent history."""

from .album import (
    DEFAULT_PROJECT_FILENAME,
    STORAGE_MODE_ABSOLUTE,
    STORAGE_MODE_RELATIVE,
    AlbumProject,
    BookPage,
    FamilyMember,
    PhotoItem,
    SlotPlacement,
    calculate_age_label,
    compute_file_fingerprint,
)
from .book_format import BookFormat, builtin_formats, list_saved_formats, load_format_file, save_format_file
from .page_sizes import COMMON_PAGE_SIZES, PageSizePreset, format_dimensions, inches_to_mm, mm_to_inches
from .recent_projects import RecentProjectEntry, RecentProjectsStore
from .templates import PAGE_TEMPLATES, PageTemplate, SlotSpec, get_template

__all__ = [
    "AlbumProject",
    "BookFormat",
    "BookPage",
    "COMMON_PAGE_SIZES",
    "DEFAULT_PROJECT_FILENAME",
    "FamilyMember",
    "PAGE_TEMPLATES",
    "PageSizePreset",
    "PageTemplate",
    "PhotoItem",
    "RecentProjectEntry",
    "RecentProjectsStore",
    "STORAGE_MODE_ABSOLUTE",
    "STORAGE_MODE_RELATIVE",
    "SlotPlacement",
    "SlotSpec",
    "builtin_formats",
    "calculate_age_label",
    "compute_file_fingerprint",
    "format_dimensions",
    "get_template",
    "inches_to_mm",
    "list_saved_formats",
    "load_format_file",
    "mm_to_inches",
    "save_format_file",
]
