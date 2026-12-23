"""Parked-only demonstration audio. Never publishes a driving alert."""
import os
import sys
import time
import wave
from pathlib import Path


def _ready(sm):
  from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import preview_allowed
  try:
    pandas = sm["pandaStates"]
    ignition = any(p.ignitionLine or p.ignitionCan for p in pandas)
    controls = any(p.controlsAllowed or p.controlsAllowedLateral or p.controlsAllowedLongitudinal for p in pandas)
    return preview_allowed(sm, bool(sm["deviceState"].started), ignition, controls)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def main():
  if len(sys.argv) != 3:
    return 2
  try:
    parent = int(sys.argv[2])
  except ValueError:
    return 2
  if parent <= 1 or os.getppid() != parent:
    return 2
  import cereal.messaging as messaging
  import numpy as np
  import sounddevice as sd
  from openpilot.common.basedir import BASEDIR
  from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import REVIEW_FILENAMES

  if sys.argv[1] not in REVIEW_FILENAMES:
    return 2
  root = (Path(BASEDIR) / "selfdrive/assets/sounds").resolve()
  path = (root / sys.argv[1]).resolve()
  if path.parent != root or path.name not in REVIEW_FILENAMES:
    return 2
  with wave.open(str(path), "rb") as wav:
    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 48000, "NONE"):
      return 2
    frames = wav.getnframes()
    if not 0 < frames <= 5 * 48000:
      return 2
    raw = wav.readframes(frames)
    if len(raw) != frames * 2:
      return 2
    samples = np.frombuffer(raw, dtype="<i2").copy()

  # Independent read-only guard, including if the parent UI stalls or exits.
  if os.getppid() != parent:
    return 2
  sm = messaging.SubMaster(["deviceState", "pandaStates", "managerState"])
  deadline = time.monotonic() + 1.5
  while time.monotonic() < deadline and os.getppid() == parent:
    sm.update(50)
    if _ready(sm):
      break
  else:
    return 2
  if not _ready(sm) or os.getppid() != parent:
    return 2
  try:
    sd.play(samples, 48000, blocking=False)
    stream = sd.get_stream()
    deadline = time.monotonic() + 5.2
    while stream.active:
      sm.update(50)
      if time.monotonic() >= deadline or os.getppid() != parent or not _ready(sm):
        return 2
    return 0
  finally:
    sd.stop()


if __name__ == "__main__":
  raise SystemExit(main())
