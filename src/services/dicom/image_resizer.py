"""DICOM Image Resizing Service

Provides resizing functionality for DICOM images while maintaining aspect ratio.
"""

import logging
import os

import numpy as np
from PIL import Image
from pydicom import Dataset
from pydicom.pixels.processing import apply_voi_lut

logger = logging.getLogger(__name__)

# Mammography images are unsigned with an identity modality rescale, so a
# viewer's display chain is the VOI LUT then polarity.
VOI_LUT_KEYWORDS = (
    "WindowCenter",
    "WindowWidth",
    "WindowCenterWidthExplanation",
    "VOILUTFunction",
    "VOILUTSequence",
)
# Padding values describe the stored pixels; after the transforms they would
# point at real image content.
PIXEL_PADDING_KEYWORDS = ("PixelPaddingValue", "PixelPaddingRangeLimit")


class ImageResizer:
    def __init__(self, thumbnail_size: int | None = None):
        self.thumbnail_size = (
            thumbnail_size if thumbnail_size is not None else int(os.getenv("DICOM_THUMBNAIL_SIZE", "400"))
        )

    def _calculate_thumbnail_dimensions(self, original_cols: int, original_rows: int) -> tuple[int, int]:
        aspect_ratio = original_cols / original_rows
        if original_cols > original_rows:
            new_cols = self.thumbnail_size
            new_rows = int(self.thumbnail_size / aspect_ratio)
        else:
            new_rows = self.thumbnail_size
            new_cols = int(self.thumbnail_size * aspect_ratio)
        return new_cols, new_rows

    def _displays_inverted(self, ds: Dataset) -> bool:
        """In MONOCHROME1 greyscale, low pixel values display bright."""
        return getattr(ds, "PhotometricInterpretation", "") == "MONOCHROME1"

    def _white_point(self, ds: Dataset) -> float:
        """The value that displays as white: the top of an explicit LUT's
        output, otherwise of the stored pixel range (windowing maps into
        it, and without any VOI the stored values already lie in it)."""
        bits = ds.VOILUTSequence[0].LUTDescriptor[2] if "VOILUTSequence" in ds else ds.BitsStored
        return float(2**bits - 1)

    def _to_display_values(self, ds: Dataset) -> np.ndarray:
        """Stored pixels to brightness in [0, 1], as a viewer would show them."""
        values = apply_voi_lut(ds.pixel_array, ds).astype(np.float32)
        white = self._white_point(ds)
        if self._displays_inverted(ds):
            values = white - values
        return np.clip(values / white, 0.0, 1.0)

    def _to_pil_image(self, ds: Dataset) -> Image.Image:
        """An 8-bit greyscale image of the pixels as displayed."""
        display = self._to_display_values(ds)
        return Image.fromarray((display * 255).astype(np.uint8), mode="L")

    def _from_pil_image(self, img: Image.Image, ds: Dataset) -> np.ndarray:
        """Scale back into the declared pixel range so BitsStored/HighBit stay true."""
        declared_max = 2**ds.BitsStored - 1
        dtype = np.uint8 if ds.BitsAllocated == 8 else np.uint16
        return np.rint(np.array(img).astype(np.float32) / 255 * declared_max).astype(dtype)

    def _mark_transforms_applied(self, ds: Dataset) -> None:
        """Describe the output pixels as what they now are: bright is high,
        nothing left for a viewer to apply."""
        for keyword in VOI_LUT_KEYWORDS + PIXEL_PADDING_KEYWORDS:
            ds.pop(keyword, None)
        ds.PhotometricInterpretation = "MONOCHROME2"
        if "PresentationLUTShape" in ds:
            ds.PresentationLUTShape = "IDENTITY"

    def resize(self, ds: Dataset) -> Dataset:
        original_rows = ds.Rows
        original_cols = ds.Columns

        # Skip if already smaller than thumbnail size
        if original_rows <= self.thumbnail_size and original_cols <= self.thumbnail_size:
            logger.info(
                f"Image {original_cols}x{original_rows} already smaller than {self.thumbnail_size}, skipping resize"
            )
            return ds

        # Calculate new dimensions
        new_cols, new_rows = self._calculate_thumbnail_dimensions(original_cols, original_rows)
        logger.info(f"Resizing from {original_cols}x{original_rows} to {new_cols}x{new_rows}")

        # Convert DICOM to PIL Image
        img = self._to_pil_image(ds)

        # Resize
        img_resized = img.resize((new_cols, new_rows), Image.Resampling.LANCZOS)

        # Convert back to DICOM pixel data
        resized_array = self._from_pil_image(img_resized, ds)

        # Update dataset
        ds.PixelData = resized_array.tobytes()
        ds.Rows = new_rows
        ds.Columns = new_cols
        self._mark_transforms_applied(ds)

        return ds
