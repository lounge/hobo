"""The camera, with a stand-in for OpenCV."""

import sys

import numpy as np
import pytest
from bindle.camera import FileCamera, WebCamera, open_camera


class FakeCV:
    """Stands in for the cv2 module: a camera that gives `frames`, then nothing."""

    INTER_AREA, IMWRITE_JPEG_QUALITY = 3, 1

    def __init__(self, frames=(), opens=True, cameras=None):
        self.frames, self.opens = list(frames), opens
        self.cameras = cameras  # how many there are, if the number asked for matters
        self.opened, self.released, self.encoded = [], 0, []

    def VideoCapture(self, index):
        self.opened.append(index)
        return self

    def isOpened(self):
        return self.opens and (self.cameras is None or self.opened[-1] < self.cameras)

    def read(self):
        return (True, self.frames.pop(0)) if self.frames else (False, None)

    def release(self):
        self.released += 1

    def resize(self, frame, size, interpolation):
        return np.zeros((size[1], size[0], 3), np.uint8)

    def imencode(self, kind, frame, options):
        self.encoded.append((kind, frame.shape, options))
        return True, np.frombuffer(b"\xff\xd8 jpeg", np.uint8)


def _frame(width, height, value=0):
    return np.full((height, width, 3), value, np.uint8)


def test_a_picture_is_taken_once_the_camera_has_found_its_light_and_made_smaller(monkeypatch):
    # The early frames are black and brighten; the camera is wider than a model needs.
    light = [0, 0, 0, 10, 30, 50, 60, 66, 70, 72, 73, 73, 73, 73, 73, 73, 73, 73, 73, 73]
    cv = FakeCV([_frame(1920, 1080, value=v) for v in light])
    monkeypatch.setitem(sys.modules, "cv2", cv)
    assert WebCamera(1).snap() == b"\xff\xd8 jpeg"
    assert cv.opened == [1] and cv.released == 1  # closed again: its light goes out
    assert cv.encoded == [(".jpg", (432, 768, 3), [1, 80])]
    assert len(cv.frames) == 6  # read until it was steady, and no longer


def test_a_black_picture_is_not_sent(monkeypatch):
    cv = FakeCV([_frame(640, 480) for _ in range(200)])
    monkeypatch.setitem(sys.modules, "cv2", cv)
    with pytest.raises(RuntimeError, match="camera 0 gave a black picture"):
        WebCamera().snap()
    assert cv.released == 1 and len(cv.frames) == 110 and not cv.encoded


def test_the_camera_is_opened_once_to_be_allowed(monkeypatch):
    cv = FakeCV()
    monkeypatch.setitem(sys.modules, "cv2", cv)
    WebCamera(1).allow()
    assert cv.opened == [1] and cv.released == 1


def test_a_small_picture_is_left_as_it_is(monkeypatch):
    cv = FakeCV([_frame(640, 480, value=90)])
    monkeypatch.setitem(sys.modules, "cv2", cv)
    WebCamera().snap()
    assert cv.encoded[0][1] == (480, 640, 3)


@pytest.mark.parametrize("cv, why", [(FakeCV(opens=False), "could not be opened"),
                                     (FakeCV(), "gave no picture")])
def test_a_camera_that_gives_nothing_says_so_and_is_closed(monkeypatch, cv, why):
    monkeypatch.setitem(sys.modules, "cv2", cv)
    with pytest.raises(RuntimeError, match=why):
        WebCamera().snap()
    assert cv.released == 1


def test_a_number_no_camera_has_now_means_the_last_one_there_is(monkeypatch, caplog):
    # The Mac's own camera is 1 while an iPhone offers itself, and 0 once it has gone.
    cv = FakeCV([_frame(640, 480, value=90)], cameras=1)
    monkeypatch.setitem(sys.modules, "cv2", cv)
    assert WebCamera(2).snap() == b"\xff\xd8 jpeg"
    assert cv.opened == [2, 1, 0] and cv.released == 3  # each one closed again
    assert "looking through camera 0" in caplog.text


def test_the_camera_is_what_the_config_names(tmp_path):
    assert open_camera(None) is None and open_camera("") is None
    assert isinstance(open_camera(0), WebCamera) and open_camera(2).index == 2
    assert open_camera(True).index == 0 and open_camera(False) is None  # "camera = true"
    camera = open_camera(str(tmp_path / "door.jpg"))
    assert isinstance(camera, FileCamera) and camera.path == tmp_path / "door.jpg"


def test_a_picture_from_a_file_is_sent_as_the_cameras_are(tmp_path):
    # With the real OpenCV. A photo as a phone takes it is larger than Hobo takes in one
    # message (4 MiB), and Hobo closed the connection over it; and Hobo reads JPEG or PNG.
    import cv2

    noise = np.random.default_rng(0).integers(0, 256, (1500, 2000, 3), np.uint8)
    path = tmp_path / "door.png"
    cv2.imwrite(str(path), noise)
    assert path.stat().st_size > 4 * 2**20
    picture = FileCamera(str(path)).snap()
    assert picture[:2] == b"\xff\xd8" and len(picture) < 2**20
    assert cv2.imdecode(np.frombuffer(picture, np.uint8), cv2.IMREAD_COLOR).shape == (576, 768, 3)


@pytest.mark.parametrize("content, why", [(None, "No such file"),
                                          (b"not a picture", "is not a picture")])
def test_a_file_that_is_no_picture_says_so(tmp_path, content, why):
    path = tmp_path / "door.jpg"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(OSError if content is None else RuntimeError, match=why):
        FileCamera(str(path)).snap()
