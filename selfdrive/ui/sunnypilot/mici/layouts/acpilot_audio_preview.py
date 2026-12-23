"""Single, bounded audition of a review-only WAV file in a child process."""
import sys
import wave
from pathlib import Path

import numpy as np


def main():
  # Only trust explicitly selected local review assets. Never accept arbitrary
  # audio sources or publish messages to the on-road alert system.
  from openpilot.common.basedir import BASEDIR
  from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import REVIEW_FILENAMES
  root = (Path(BASEDIR) / "selfdrive/assets/sounds").resolve()
  path = Path(sys.argv[1]).resolve()
  if path.parent != root or path.name not in REVIEW_FILENAMES:
    raise ValueError("Not a review asset")
  with wave.open(str(path), "rb") as wav:
    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 48000, "NONE"):
      raise ValueError("Invalid preview WAV format")
    if wav.getnframes() > 5 * 48000:
      raise ValueError("Preview exceeds five seconds")
    samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").copy()

  # Separate playback process, never modifies soundd or injects an alert.
  import sounddevice as sd
  sd.play(samples, 48000, blocking=True)


if __name__ == "__main__":
  main()
