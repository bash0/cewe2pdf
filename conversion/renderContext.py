"""Values shared by the page-rendering helpers.

The converter still has some long-established module globals.  New rendering
helpers should receive this object instead of growing their own long list of
configuration and resource arguments.
"""

from dataclasses import dataclass, field
from typing import Any

from PIL import Image
from reportlab.lib.units import mm

from images.utils import DEFAULT_GEO_LINK_URL_TEMPLATE


@dataclass
class RenderContext:
    """Resources and conversion settings for one call to :func:`convertMcf`."""

    mcf_to_reportlab: float
    image_resolution: int
    image_quality: int
    background_resolution: int
    image_resampling_filter: Any
    default_config_section: Any
    clipart_files: dict[int, str]
    clipart_paths: tuple[str, ...]
    passepartout_folders: tuple[str, ...] = ()
    line_scales: Any = None
    geo_links_enabled: bool = False
    geo_link_hotspot_size_mm: float = 10
    geo_link_url_template: str = DEFAULT_GEO_LINK_URL_TEMPLATE
    qr_code_links: dict[str, str] = field(default_factory=dict)
    qr_video_names: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_setup(
        cls, setup, *, mcf_to_reportlab=mm / 10, image_quality=86,
        image_resampling_filter=Image.Resampling.LANCZOS
    ):
        """Use the same configuration defaults for batch and prepared rendering."""
        return cls(mcf_to_reportlab, setup.image_resolution, image_quality,
            setup.background_resolution, image_resampling_filter,
            setup.default_config_section, setup.clipart_files, setup.clipart_paths,
            setup.passepartout_folders, setup.line_scales, setup.geo_links_enabled,
            setup.geo_link_hotspot_size_mm, setup.geo_link_url_template,
            setup.qr_code_links, setup.qr_video_names)
