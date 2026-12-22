"""The duration that ``ffprobe`` reads from a recorded video."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.e2e.demos.encode import FfmpegError
from tests.e2e.demos.recorder import (
    probe_duration,
)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not on the PATH")
def test_probe_duration_reads_the_container_duration(tmp_path: Path) -> None:
    video = tmp_path / "two-seconds.webm"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=64x64:r=25:d=2",
            "-c:v",
            "libvpx-vp9",
            str(video),
        ],
        check=True,
    )

    assert probe_duration(video) == pytest.approx(2.0, abs=0.1)


@pytest.mark.skipif(
    shutil.which("ffprobe") is None, reason="ffprobe is not on the PATH"
)
def test_probe_duration_raises_for_a_file_that_is_not_a_video(tmp_path: Path) -> None:
    text = tmp_path / "raw.webm"
    text.write_text("not a video")

    with pytest.raises(FfmpegError, match="no duration"):
        probe_duration(text)
