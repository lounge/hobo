"""The bindle's eye: one picture, taken when Hobo asks for it."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

import numpy as np

log = logging.getLogger(__name__)

MAX_SIDE = 768  # pixels on the longer side; at 1024 the vision model took 0.4 s longer to begin
# A camera's first frames are black and then brighten for a second or two, until it
# has found its exposure: frames are read until the brightness (0 to 255) changes by
# less than STEADY of itself over SETTLE_FRAMES of them, MAX_FRAMES at most. Waiting
# for it to stop altogether took two seconds more, for a picture a model reads no better.
SETTLE_FRAMES = 5
STEADY = 0.06
MAX_FRAMES = 90
BLACK = 2.0  # a picture no brighter than this shows nothing: a covered or sleeping camera


class Camera(Protocol):
    def snap(self) -> bytes:
        """A picture of what the camera sees now, as a JPEG. Blocking."""


class WebCamera:
    """A camera of this machine, by its number: 0 is the first."""

    def __init__(self, index: int = 0) -> None:
        self.index = index

    def allow(self) -> None:
        """Open the camera once, on the program's main thread. macOS asks the person
        whether the program may use the camera the first time it is opened, and can
        only ask from there; a picture is taken in another thread."""
        import cv2

        cv2.VideoCapture(self.index).release()

    def snap(self) -> bytes:
        import cv2

        # Opened for each picture and closed after it, though that takes a moment: the
        # camera's light is then on only while it is looking.
        camera = cv2.VideoCapture(self.index)
        try:
            # A machine's cameras are numbered anew as they come and go: a Mac's own is
            # 1 while a nearby iPhone offers itself, and 0 when it does not. A number
            # that no camera has now is taken to mean the last one there is.
            index = self.index
            while not camera.isOpened() and index > 0:
                camera.release()
                index -= 1
                camera = cv2.VideoCapture(index)
            if not camera.isOpened():
                raise RuntimeError("the camera could not be opened")
            if index != self.index:
                log.warning("camera %d could not be opened: looking through camera %d",
                            self.index, index)
            frame, light = None, []
            for _ in range(MAX_FRAMES):
                ok, read = camera.read()
                if not ok:
                    break
                frame = read
                light.append(float(frame.mean()))
                if (len(light) > SETTLE_FRAMES and light[-1] > BLACK
                        and abs(light[-1] - light[-1 - SETTLE_FRAMES]) < STEADY * light[-1]):
                    break
            if frame is None:
                raise RuntimeError("the camera gave no picture")
            if light[-1] <= BLACK:
                raise RuntimeError(f"camera {index} gave a black picture: it is "
                                   "covered or asleep, or another camera is the one meant")
        finally:
            camera.release()
        return _jpeg(frame)


class FileCamera:
    """A picture file in place of the camera, as a recording stands in for the microphone.
    Sent as the camera's pictures are: a photo as a phone takes it is larger than Hobo
    takes in one message (4 MiB), which closed the connection, and Hobo reads JPEG or PNG
    alone."""

    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def snap(self) -> bytes:
        import cv2

        data = np.frombuffer(self.path.read_bytes(), np.uint8)
        frame = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
        if frame is None:
            raise RuntimeError(f"{self.path} is not a picture that can be read, as a JPEG or "
                               "a PNG is")
        return _jpeg(frame)


def _jpeg(frame) -> bytes:
    """A picture as Hobo is sent it: MAX_SIDE at most on its longer side, as a JPEG."""
    import cv2

    height, width = frame.shape[:2]
    scale = MAX_SIDE / max(height, width)
    if scale < 1:
        size = (round(width * scale), round(height * scale))
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise RuntimeError("the picture could not be made into a JPEG")
    return jpeg.tobytes()


def open_camera(setting: int | str | bool | None) -> Camera | None:
    """The camera named by `camera` under `[bindle]`: its number, or the path of a
    picture to send in its place. None, as when nothing is set, is no camera, and `true`
    the first: as a number it would have been the second (`int(True)`)."""
    if setting is None or setting is False or setting == "":
        return None
    if setting is True:
        return WebCamera(0)
    if isinstance(setting, str):
        return FileCamera(setting)
    return WebCamera(int(setting))
