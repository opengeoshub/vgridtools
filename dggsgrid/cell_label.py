# -*- coding: utf-8 -*-
"""Shared canvas cell-ID labels for DGGS Viz overlays."""

from __future__ import annotations

from math import log2

from qgis.core import QgsCoordinateTransform, QgsPointXY, QgsProject
from qgis.gui import QgsMapCanvasItem
from qgis.PyQt.QtCore import QRectF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from qgis.PyQt.QtWidgets import QAction, QApplication

from ..settings import settings
from ..utils.latlon import epsg4326


def should_show_cell_ids(scale: float) -> bool:
    zoom = 29.1402 - log2(scale)
    return bool(settings.cellID) and zoom > 1


def map_point_to_lonlat(map_point):
    canvas_crs = QgsProject.instance().crs()
    point = QgsPointXY(map_point)
    if canvas_crs != epsg4326:
        transform = QgsCoordinateTransform(
            canvas_crs, epsg4326, QgsProject.instance()
        )
        point = transform.transform(point)
    return point.x(), point.y()


class DggsCellLabelItem(QgsMapCanvasItem):
    """Centered black text with a white buffer (halo), no frame box."""

    def __init__(self, canvas, map_point, text):
        super().__init__(canvas)
        self._map_point = map_point
        self._text = str(text)
        self._font = QFont()
        self._font.setPointSize(int(getattr(settings, "cellIDSize", 10) or 10))
        self._path = self._build_path()
        self._bounds = self._path.boundingRect().adjusted(-3, -3, 3, 3)
        self.updatePosition()

    def text(self):
        return self._text

    def _build_path(self):
        path = QPainterPath()
        path.addText(0, 0, self._font, self._text)
        br = path.boundingRect()
        path.translate(-br.center().x(), -br.center().y())
        return path

    def updatePosition(self):
        self.setPos(self.toCanvasCoordinates(self._map_point))

    def boundingRect(self):
        return self._bounds

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        buffer_pen = QPen(
            QColor(255, 255, 255),
            3,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.strokePath(self._path, buffer_pen)
        painter.fillPath(self._path, QColor(0, 0, 0))


class CellIdVizMixin:
    """
    Mixin for DGGS Viz grids.

    Subclasses must define:
      - _cell_id_enabled_attr: attribute name for enabled flag
      - _cell_id_menu_name: context-menu action text
      - _cell_id_at_lonlat(self, lon, lat) -> str | None
    """

    _cell_id_enabled_attr = "enabled"
    _cell_id_menu_name = "Copy Cell ID"

    def _setup_cell_id_viz(self):
        self._cell_id_annotations = []
        self.canvas.contextMenuAboutToShow.connect(self._on_cell_id_context_menu)

    def _teardown_cell_id_viz(self):
        try:
            self.canvas.contextMenuAboutToShow.disconnect(
                self._on_cell_id_context_menu
            )
        except Exception:  # nosec B110
            pass
        self._clear_cell_id_annotations()

    def _clear_cell_id_annotations(self):
        for item in getattr(self, "_cell_id_annotations", []):
            try:
                self.canvas.scene().removeItem(item)
            except Exception:  # nosec B110
                pass
            try:
                item.deleteLater()
            except Exception:  # nosec B110
                pass
        self._cell_id_annotations = []

    def _add_cell_id_annotation(self, cell_id, cell_polygon, canvas_crs):
        """Place centered black text with white buffer at the cell centroid."""
        if cell_id is None or cell_polygon is None:
            return
        try:
            centroid = cell_polygon.centroid
            point = QgsPointXY(centroid.x, centroid.y)
            if canvas_crs != epsg4326:
                transform = QgsCoordinateTransform(
                    epsg4326, canvas_crs, QgsProject.instance()
                )
                point = transform.transform(point)
            item = DggsCellLabelItem(self.canvas, point, cell_id)
            self._cell_id_annotations.append(item)
        except Exception:  # nosec B110
            pass

    def _copy_cell_id_text(self, text):
        QApplication.clipboard().setText(str(text))
        self.iface.mainWindow().statusBar().showMessage(
            f"Copied: {text}", 3000
        )

    def _on_cell_id_context_menu(self, menu, event):
        if not getattr(self, self._cell_id_enabled_attr, False):
            return
        try:
            lon, lat = map_point_to_lonlat(event.mapPoint())
            cell_id = self._cell_id_at_lonlat(lon, lat)
        except Exception:
            return
        if not cell_id:
            return

        action = QAction(self._cell_id_menu_name, menu)
        action.triggered.connect(
            lambda _checked=False, text=str(cell_id): self._copy_cell_id_text(text)
        )
        actions = menu.actions()
        inserted = False
        for i, existing in enumerate(actions):
            label = existing.text().replace("&", "")
            if "copy coordinate" in label.lower():
                if i + 1 < len(actions):
                    menu.insertAction(actions[i + 1], action)
                else:
                    menu.addAction(action)
                inserted = True
                break
        if not inserted:
            menu.addAction(action)

    def _cell_id_at_lonlat(self, lon, lat):
        raise NotImplementedError
