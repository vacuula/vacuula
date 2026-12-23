import base64
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vacuula_server.db import Base
from vacuula_server.gen4 import app
from vacuula_server.models import robot as _robot  # noqa: F401 - registers the "robot" table
from vacuula_server.models.persistent_map import Boundary, FloorPlan

SERIAL = "SERIAL-1"
SIZE = 100


class TestPromoteIncompleteBoundaries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, expire_on_commit=False)

        map_dir = Path(tmp.name) / SERIAL / "map-1"
        map_dir.mkdir(parents=True)
        for name in ("rank_binary.pgm.nz", "real_binary.pgm.nz"):
            (map_dir / name).write_bytes(zlib.compress(b"P5"))

        def answer(conn, payload, slot=None):
            if slot is not None:
                slot.status = 200
                slot.event.set()
            return "1", None

        for target, value in (
            ("get_session", self.Session),
            ("MAPS_DIR", Path(tmp.name)),
            ("robot_connections", {SERIAL: object()}),
            ("robot_send_request", answer),
        ):
            patcher = mock.patch.object(app, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        with self.Session() as session:
            session.add(FloorPlan(
                id="map-1", robot=SERIAL, name="map", promoted=True,
                in_maps_list=True, base=[0, 0, 0], origin=[0, 0],
                resolution=40, alignment=0, imgsize=[SIZE, SIZE], created_at="now",
            ))
            session.commit()

    def promote(self, function, type, vertices):
        with self.Session() as session:
            session.add(Boundary(
                id="b-1", floorplan="map-1", name="b", color="#000000",
                type=type, function=function, vertices=vertices, enabled=True,
            ))
            session.commit()

        req = mock.Mock()
        app.post_promote(req, SERIAL, "map-1")

        req.send_ok.assert_called_once()
        with self.Session() as session:
            floorplan = session.get(FloorPlan, "map-1")
        assert floorplan is not None
        self.assertTrue(floorplan.promoted)
        return req.send_ok.call_args.args[0]

    def nogo_pixels(self, payload):
        raw = zlib.decompress(base64.b64decode(payload["nogo_track"]["binary"]))
        return raw[-SIZE * SIZE * 2:]

    def test_nogo_line_without_points(self):
        payload = self.promote("nogo", "polyline", [])
        self.assertFalse(any(self.nogo_pixels(payload)))

    def test_nogo_zone_with_one_point(self):
        payload = self.promote("nogo", "polygon", [[0.5, 0.5]])
        self.assertFalse(any(self.nogo_pixels(payload)))

    def test_cleaning_zone_without_points(self):
        payload = self.promote("cleaning", "polygon", [])
        self.assertEqual(payload["cleaning_tracks"], [])

    def test_complete_nogo_line_is_still_drawn(self):
        payload = self.promote("nogo", "polyline", [[0.1, 0.1], [0.9, 0.9]])
        self.assertTrue(any(self.nogo_pixels(payload)))


if __name__ == "__main__":
    unittest.main()
