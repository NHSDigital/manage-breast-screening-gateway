import numpy as np

from services.dicom.image_compressor import UNCOMPRESSED_TRANSFER_SYNTAXES
from services.dicom.image_resizer import ImageResizer


def resized_pixels(ds, dtype=np.uint16):
    return np.frombuffer(ds.PixelData, dtype=dtype).reshape(ds.Rows, ds.Columns)


def two_bands(ds, top, bottom, dtype=np.uint16):
    """A 900x900 image whose top half is `top` and bottom half `bottom`."""
    pixels = np.full((900, 900), top, dtype=dtype)
    pixels[450:, :] = bottom
    ds.Rows = 900
    ds.Columns = 900
    ds.PixelData = pixels.tobytes()


class TestImageResizer:
    def test_resize_large_image_maintains_aspect_ratio(self, dataset_with_pixels):
        """Test resizing large images maintains aspect ratio."""
        dataset_with_pixels.Rows = 4000
        dataset_with_pixels.Columns = 3000
        dataset_with_pixels.PixelData = np.zeros((4000, 3000), dtype=np.uint16).tobytes()

        subject = ImageResizer(thumbnail_size=512)
        resized_ds = subject.resize(dataset_with_pixels)

        assert resized_ds.Columns == 384
        assert resized_ds.Rows == 512
        assert resized_ds.file_meta.TransferSyntaxUID in UNCOMPRESSED_TRANSFER_SYNTAXES

    def test_resize_skips_small_images(self, dataset_with_pixels):
        """Test that images smaller than thumbnail size are not upscaled."""
        # 256x256 is smaller than default 512 thumbnail
        subject = ImageResizer()
        resized_ds = subject.resize(dataset_with_pixels)

        assert resized_ds.Rows == 256
        assert resized_ds.Columns == 256

    def test_resize_preserves_bit_depth(self, dataset_with_pixels):
        """Resize preserves bit depth."""
        dataset_with_pixels.Rows = 1000
        dataset_with_pixels.Columns = 1000
        dataset_with_pixels.BitsAllocated = 16
        dataset_with_pixels.PixelData = np.zeros((1000, 1000), dtype=np.uint16).tobytes()

        subject = ImageResizer(thumbnail_size=512)
        resized_ds = subject.resize(dataset_with_pixels)

        assert resized_ds.BitsAllocated == 16

    def test_resize_applies_voi_window_to_pixel_values(self, dataset_with_pixels):
        """Two values above the VOI window both come out at full brightness."""
        two_bands(dataset_with_pixels, top=3000, bottom=4000)
        dataset_with_pixels.WindowCenter = 1000
        dataset_with_pixels.WindowWidth = 200

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        resized = resized_pixels(resized_ds)
        assert resized[75, 150] == 65535
        assert resized[225, 150] == 65535

    def test_resize_keeps_output_within_declared_bit_depth(self, dataset_with_pixels):
        """A 12-bit image stays within 12 bits whatever the VOI output range."""
        two_bands(dataset_with_pixels, top=3000, bottom=4000)
        dataset_with_pixels.BitsStored = 12
        dataset_with_pixels.HighBit = 11
        dataset_with_pixels.WindowCenter = 1000
        dataset_with_pixels.WindowWidth = 200

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        assert resized_pixels(resized_ds).max() == 4095
        assert resized_ds.BitsStored == 12
        assert resized_ds.HighBit == 11

    def test_resize_inverts_monochrome1(self, dataset_with_pixels):
        """MONOCHROME1 pixels are flipped and the dataset relabelled as
        bright-is-high, with no presentation inversion left."""
        two_bands(dataset_with_pixels, top=0, bottom=4000)
        dataset_with_pixels.PhotometricInterpretation = "MONOCHROME1"
        dataset_with_pixels.PresentationLUTShape = "INVERSE"

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        resized = resized_pixels(resized_ds)
        # The originally low (= displayed bright) top half is now the high values
        assert resized[75, 150] > resized[225, 150]
        assert resized_ds.PhotometricInterpretation == "MONOCHROME2"
        assert resized_ds.PresentationLUTShape == "IDENTITY"

    def test_resize_applies_voi_to_8bit_images(self, dataset_with_pixels):
        """8-bit images get the same transform rather than losing their
        VOI attributes unapplied."""
        two_bands(dataset_with_pixels, top=100, bottom=200, dtype=np.uint8)
        dataset_with_pixels.BitsAllocated = 8
        dataset_with_pixels.BitsStored = 8
        dataset_with_pixels.HighBit = 7
        dataset_with_pixels.WindowCenter = 50
        dataset_with_pixels.WindowWidth = 20

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        resized = resized_pixels(resized_ds, dtype=np.uint8)
        assert resized[75, 150] == 255
        assert resized[225, 150] == 255
        assert "WindowCenter" not in resized_ds

    def test_resize_preserves_brightness_without_voi(self, dataset_with_pixels):
        """With no VOI transform the stored values are already display
        values: an unwindowed 8-bit 100/200 stays 100/200 rather than being
        stretched to 0/255."""
        two_bands(dataset_with_pixels, top=100, bottom=200, dtype=np.uint8)
        dataset_with_pixels.BitsAllocated = 8
        dataset_with_pixels.BitsStored = 8
        dataset_with_pixels.HighBit = 7

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        resized = resized_pixels(resized_ds, dtype=np.uint8)
        assert resized[75, 150] == 100
        assert resized[225, 150] == 200

    def test_resize_removes_pixel_padding_attributes(self, dataset_with_pixels):
        """Padding values describe the stored pixels; after inversion they
        would point at real image content."""
        two_bands(dataset_with_pixels, top=0, bottom=4000)
        dataset_with_pixels.PhotometricInterpretation = "MONOCHROME1"
        dataset_with_pixels.PixelPaddingValue = 65535

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        assert "PixelPaddingValue" not in resized_ds

    def test_resize_removes_voi_attributes(self, dataset_with_pixels):
        """The baked-in VOI attributes are dropped from the dataset."""
        dataset_with_pixels.Rows = 900
        dataset_with_pixels.Columns = 900
        dataset_with_pixels.PixelData = np.zeros((900, 900), dtype=np.uint16).tobytes()
        dataset_with_pixels.WindowCenter = 2000
        dataset_with_pixels.WindowWidth = 200
        dataset_with_pixels.VOILUTFunction = "SIGMOID"

        resized_ds = ImageResizer(thumbnail_size=300).resize(dataset_with_pixels)

        assert "WindowCenter" not in resized_ds
        assert "WindowWidth" not in resized_ds
        assert "VOILUTFunction" not in resized_ds
