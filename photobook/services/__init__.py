"""Services for image loading/caching, WYSIWYG page rendering, and PDF export."""

from .folder_scanner import ExternalImportWorker, FolderScannerWorker
from .image_cache import ImageCache, apply_rotation_image, apply_rotation_pixmap
from .page_renderer import (
    ComputedPageLayout,
    ComputedSlotGeometry,
    PageRenderer,
    compute_image_draw_rect,
    resolve_slot_ages_line,
)
from .path_fixer import (
    PathMatchProposal,
    PathScanWorker,
    find_folder_relinks,
    find_prefix_relinks,
    group_missing_by_folder,
    infer_prefix_mapping,
    scan_and_match_missing,
)
from .pdf_exporter import ExportOptions, PdfExporter

__all__ = [
    "ComputedPageLayout",
    "ComputedSlotGeometry",
    "ExportOptions",
    "ExternalImportWorker",
    "FolderScannerWorker",
    "ImageCache",
    "PageRenderer",
    "PathMatchProposal",
    "PathScanWorker",
    "PdfExporter",
    "apply_rotation_image",
    "apply_rotation_pixmap",
    "compute_image_draw_rect",
    "find_folder_relinks",
    "find_prefix_relinks",
    "group_missing_by_folder",
    "infer_prefix_mapping",
    "resolve_slot_ages_line",
    "scan_and_match_missing",
]
