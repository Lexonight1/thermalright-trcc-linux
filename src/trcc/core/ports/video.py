"""VideoTool — the work a video needs done (ffmpeg / ffprobe today)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ..models import VideoExportRequest

if TYPE_CHECKING:
    from ..models import VideoDecodeRequest, VideoProbe
    from .modules import FrameSource


# =========================================================================
# VideoTool — the work a video needs done (ffmpeg / ffprobe today)
# =========================================================================


class VideoDecode(ABC):
    """A decode the :class:`VideoTool` is running on its own thread, filling
    the frames it was handed (#264: playback starts on the first frames, the
    rest arrives behind).  A decode that fails partway keeps what it decoded;
    one that fails before any frame leaves :attr:`error` for the caller."""

    @property
    @abstractmethod
    def error(self) -> str:
        """Why the decode failed, "" while it has not."""

    @property
    @abstractmethod
    def done(self) -> bool:
        """Whether the decode has ended -- finished, failed or cancelled."""

    @abstractmethod
    def wait_for(self, frames: int, timeout: float) -> int:
        """Until *frames* have arrived or the decode ended; how many there are."""

    @abstractmethod
    def wait_done(self, timeout: float | None = None) -> bool:
        """Until the decode ended; whether it did."""

    @abstractmethod
    def cancel(self) -> None:
        """Stop the decode (idempotent) -- a new video replaced it, or none plays."""


class PreviewRun(ABC):
    """One run of the trimmer's preview: the :class:`VideoTool` writing a
    clip's frames -- composed as the export encodes them, shrunk into the
    preview box -- in the background, as the C#'s ``UCVideoCut`` does
    (``UCVideoCut.cs:1507-1537``)."""

    @abstractmethod
    def frame(self, index: int) -> bytes | None:
        """Frame *index* (0-based) once it is COMPLETE -- the next one exists
        or the run has ended -- so a frame being written is never read
        half-done.  None until then, or when there is no such frame."""

    @property
    @abstractmethod
    def ended(self) -> bool:
        """Whether the tool has finished writing, one way or the other."""

    @property
    @abstractmethod
    def exit_code(self) -> int | None:
        """How the run ended; None while it is running."""

    @property
    @abstractmethod
    def error(self) -> str:
        """Why the run ended without its frames, in words for the user --
        "" while it runs, or when it ended well."""

    @abstractmethod
    def close(self) -> None:
        """Stop the run and remove its frames (idempotent)."""


class VideoTool(ABC):
    """The tool TRCC hands video work to: today the ``ffmpeg`` and
    ``ffprobe`` programs (``adapters/media/ffmpeg.py``), injected into the App
    as the renderer is.  Services ask it; none runs a program itself.  It grows
    one capability per increment of the port: probe, decode, stream, the
    export's frames, the cloud tiles and the trimmer's preview."""

    @abstractmethod
    def probe(self, path: Path) -> VideoProbe:
        """What *path* is -- its length, size, frame rate and frame count --
        from ONE read.  What the tool cannot tell is zero / None."""

    @abstractmethod
    def decode(self, request: VideoDecodeRequest, frames: list[bytes], *,
               on_done: Callable[[], None],
               on_error: Callable[[str], None] | None = None) -> VideoDecode:
        """Start decoding *request* into *frames* -- ENCODED images, appended
        as they arrive -- and return at once.  *on_done* runs once it ends,
        before :attr:`VideoDecode.done` turns true; *on_error* hears of a
        failure after the first frame.  ``ThemeError`` when it cannot start."""

    @abstractmethod
    def stream(self, url: str, size: tuple[int, int], fps: int) -> FrameSource:
        """Start reading *url* in real time, letterboxed to *size* at *fps*:
        its newest frame on demand (``FrameSource.latest``), until closed."""

    @abstractmethod
    def extract_frames(self, request: VideoExportRequest, out_dir: Path) -> None:
        """The clip *request* names, composed as the panel shows it --
        rotated, fitted to its size -- as numbered JPEGs in *out_dir*, at its
        rate.  ``VideoExportError`` when the tool fails or times out."""

    @abstractmethod
    def still(self, video: Path, png: Path) -> bool:
        """*video*'s first frame, written to *png*; whether it was.  Best
        effort: a failure is logged, never raised."""

    @abstractmethod
    def tile_gif(self, video: Path, gif: Path) -> bool:
        """A 120x120, 8 fps looping GIF of *video* -- aspect kept,
        letterboxed -- written to *gif*; whether it was.  Best effort."""

    @abstractmethod
    def lacks_decoders(self, codecs: tuple[str, ...]) -> tuple[str, ...]:
        """Which of *codecs* (``"hevc"``) this tool's build cannot decode;
        () when it has them all, or when there is no tool to ask -- a missing
        one is reported on its own."""

    @abstractmethod
    def preview(self, request: VideoExportRequest, box: tuple[int, int],
                source_wh: tuple[int, int], *, still: bool) -> PreviewRun | None:
        """Start writing *request*'s frames, composed for the panel as the
        export encodes them and shrunk into *box*, in the background; return
        at once.  *still* writes only the frame at ``request.start_ms``.
        *source_wh* is the probed source size (``(0, 0)`` unknown).  None
        when the tool cannot start -- logged, never raised."""
