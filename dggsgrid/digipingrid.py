from qgis.core import (
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
)
from qgis.PyQt.QtCore import QObject, QTimer
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import pyqtSlot

from math import log2
from ..utils.latlon import epsg4326
from ..settings import settings

# DIGIPIN imports
from vgrid.conversion.latlon2dggs import latlon2digipin
from vgrid.conversion.dggs2geo.digipin2geo import digipin2geo


from .cell_label import CellIdVizMixin, should_show_cell_ids

class DIGIPINGrid(CellIdVizMixin, QObject):
    _cell_id_enabled_attr = "digipin_enabled"
    _cell_id_menu_name = "Copy DIGIPIN ID"

    def __init__(self, vgridtools, canvas, iface):
        super(DIGIPINGrid, self).__init__()
        self.canvas = canvas
        self.vgridtools = vgridtools
        self.iface = iface

        self.digipin_marker = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.digipin_marker.setStrokeColor(
            settings.digipinColor
            if hasattr(settings, "digipinColor")
            else settings.digipinColor
        )
        self.digipin_marker.setWidth(settings.gridWidth)

        # DIGIPIN auto-update toggle and debounced extent listener
        self.digipin_enabled = False
        self._extentTimer = QTimer(self)
        self._extentTimer.setSingleShot(True)
        self._extentTimer.setInterval(150)
        self.canvas.extentsChanged.connect(self._onExtentsChanged)
        self._extentTimer.timeout.connect(self._refreshDigipinGridOnExtent)
        self._setup_cell_id_viz()
        self.removeMarker()

    def _onExtentsChanged(self):
        self._extentTimer.start()

    def digipin_grid(self):
        try:
            # Clear previous grid before drawing a new one
            self.removeMarker()
            self.digipin_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.digipin_marker.setStrokeColor(settings.digipinColor)
            self.digipin_marker.setWidth(settings.gridWidth)

            canvas_extent = self.canvas.extent()
            canvas_crs = QgsProject.instance().crs()

            scale = self.canvas.scale()
            show_labels = should_show_cell_ids(scale)
            resolution = self._get_digipin_resolution(scale)
            zoom = 29.1402 - log2(scale)
            if settings.zoomLevel:
                self.iface.mainWindow().statusBar().showMessage(
                    f"Zoom: {zoom:.2f} | DIGIPIN res: {resolution}"
                )

            min_lon, min_lat, max_lon, max_lat = (
                canvas_extent.xMinimum(),
                canvas_extent.yMinimum(),
                canvas_extent.xMaximum(),
                canvas_extent.yMaximum(),
            )

            # Transform to EPSG:4326 if needed
            if epsg4326 != canvas_crs:
                trans_to_4326 = QgsCoordinateTransform(
                    canvas_crs, epsg4326, QgsProject.instance()
                )
                transformed_extent = trans_to_4326.transform(canvas_extent)
                min_lon, min_lat, max_lon, max_lat = (
                    transformed_extent.xMinimum(),
                    transformed_extent.yMinimum(),
                    transformed_extent.xMaximum(),
                    transformed_extent.yMaximum(),
                )

            # Calculate sampling density based on resolution
            # Each level divides the cell by 4 (2x2 grid)
            base_width = 9.0  # degrees at resolution 1
            factor = 0.25 ** (resolution - 1)  # each level divides by 4
            sample_width = base_width * factor

            seen_cells = set()

            # Sample points across the bounding box
            lon = min_lon
            while lon <= max_lon:
                lat = min_lat
                while lat <= max_lat:
                    try:
                        # Get DIGIPIN code for this point at the specified resolution
                        digipin_id = latlon2digipin(lat, lon, resolution)

                        if digipin_id == "Out of Bound":
                            lat += sample_width
                            continue

                        if digipin_id in seen_cells:
                            lat += sample_width
                            continue

                        seen_cells.add(digipin_id)

                        # Get the bounds for this DIGIPIN cell
                        cell_polygon = digipin2geo(digipin_id)

                        if isinstance(
                            cell_polygon, str
                        ):  # Error like 'Invalid DIGIPIN'
                            lat += sample_width
                            continue

                        # Convert to QgsGeometry and add to rubber band
                        cell_geometry = QgsGeometry.fromWkt(cell_polygon.wkt)
                        if epsg4326 != canvas_crs:
                            trans = QgsCoordinateTransform(
                                epsg4326, canvas_crs, QgsProject.instance()
                            )
                            cell_geometry.transform(trans)
                        self.digipin_marker.addGeometry(cell_geometry, None)
                        if show_labels:
                            self._add_cell_id_annotation(
                                digipin_id, cell_polygon, canvas_crs
                            )

                    except Exception:  # nosec B110
                        # Skip cells with errors
                        pass

                    lat += sample_width
                lon += sample_width

            self.canvas.refresh()

        except Exception:
            return


    def _cell_id_at_lonlat(self, lon, lat):
        scale = self.canvas.scale()
        resolution = self._get_digipin_resolution(scale)
        digipin_id = latlon2digipin(lat, lon, resolution)
        if digipin_id == "Out of Bound":
            return None
        return digipin_id

    def enable_digipin(self, enabled: bool):
        self.digipin_enabled = bool(enabled)
        if not self.digipin_enabled:
            self.removeMarker()

    def _refreshDigipinGridOnExtent(self):
        if self.digipin_enabled:
            self.digipin_grid()

    def _get_digipin_resolution(self, scale):
        # Map scale to zoom, then to DIGIPIN resolution
        zoom = 29.1402 - log2(scale)
        # Map zoom levels to DIGIPIN precision (1-10 characters)
        if zoom < 5:
            return 1
        if zoom < 7:
            return 2
        if zoom < 9:
            return 3
        if zoom < 11:
            return 4
        if zoom < 13:
            return 5
        if zoom < 15:
            return 6
        if zoom < 17:
            return 7
        if zoom < 19:
            return 8
        if zoom < 21:
            return 9
        return 10

    @pyqtSlot()
    def removeMarker(self):
        self._clear_cell_id_annotations()
        self.digipin_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)

    def cleanup(self):
        # Disconnect signals and delete rubber band
        self._teardown_cell_id_viz()
        try:
            self._extentTimer.stop()
            try:
                self._extentTimer.timeout.disconnect(self._refreshDigipinGridOnExtent)
            except Exception:  # nosec B110
                pass
            try:
                self.canvas.extentsChanged.disconnect(self._onExtentsChanged)
            except Exception:  # nosec B110
                pass
        except Exception:  # nosec B110
            pass

        try:
            self.digipin_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.digipin_marker.deleteLater()
        except Exception:  # nosec B110
            pass
