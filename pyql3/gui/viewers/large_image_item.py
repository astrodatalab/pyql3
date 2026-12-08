"""The viewer's ImageItem: a stock `pg.ImageItem`, except while a large image is shown.

A large image (`core/lazy_image.py`) is never in memory whole. What the item holds then is
a strided overview, which it paints over the full image's extent, and a child item holds
the full-resolution tile of the region in view, drawn over the overview.

**The item's coordinates stay full-resolution display pixels.** Regions, catalog markers
and the view rotation are all expressed in the ImageItem's coordinates, and children
inherit its transform. Scaling the item to stretch the overview (`setRect`, or a
transform) would scale every region drawn on it, so the stretch is done inside `paint`
and `width()` / `height()` report the full image.
"""
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QTransform


class ViewerImageItem(pg.ImageItem):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._full_size = None
        self._step = 1
        #: The tile of the region in view. A child, so it turns with the view rotation; it
        #: is created before any region, and regions have a higher z, so they draw over it.
        self.detail = pg.ImageItem()
        self.detail.setParentItem(self)
        self.detail.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.detail.hide()
        #: `(x0, y0, x1, y1, step)` of the tile shown, or None.
        self.detail_window = None

    def set_full_size(self, size, step=1):
        """Say that the image about to be set is every `step`-th pixel of an image of
        `size` `(nx, ny)`. None: the image set is the image, as for a stock item."""
        self.prepareGeometryChange()
        self._full_size = None if size is None else (int(size[0]), int(size[1]))
        self._step = int(step)
        if size is None:
            self.clear_detail()

    def width(self):
        if self._full_size is None or self.image is None:
            return super().width()
        return self._full_size[0]

    def height(self):
        if self._full_size is None or self.image is None:
            return super().height()
        return self._full_size[1]

    def paint(self, painter, *args):
        if self._full_size is None or self.image is None:
            return super().paint(painter, *args)
        if self._renderRequired:
            self.render()
            if self._unrenderable:
                return
        if self.paintMode is not None:
            painter.setCompositionMode(self.paintMode)
        # Sample i is pixel i * step, so the samples cover a little more than the image
        # when its size is not a multiple of the step; the excess is clipped.
        nx, ny = self.image.shape[:2]
        painter.setClipRect(QRectF(0, 0, *self._full_size))
        painter.drawImage(QRectF(0, 0, nx * self._step, ny * self._step), self.qimage)

    def setLevels(self, levels, update=True):
        super().setLevels(levels, update=update)
        if self.detail_window is not None:
            self.detail.setLevels(levels, update=update)

    def setLookupTable(self, lut, update=True):
        super().setLookupTable(lut, update=update)
        if self.detail_window is not None:
            self.detail.setLookupTable(lut, update=update)

    def set_detail(self, rendered, x0, y0, step):
        """Show `rendered`, every `step`-th pixel from `(x0, y0)`, over the overview, with
        the overview's levels and colours."""
        nx, ny = rendered.shape[:2]
        self.detail_window = (x0, y0, x0 + nx * step, y0 + ny * step, step)
        self.detail.setImage(rendered, autoLevels=False, levels=self.levels)
        self.detail.setLookupTable(self.lut)
        self.detail.setTransform(QTransform().translate(x0, y0).scale(step, step))
        self.detail.show()

    def clear_detail(self):
        if self.detail_window is None:
            return
        self.detail_window = None
        self.detail.hide()
        self.detail.clear()
