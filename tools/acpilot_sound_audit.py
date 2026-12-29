"""Preserve the exact existing ACpilot WAV assets in an offline preview directory.

The source must be the pinned Stable checkout. Never writes to soundd or
installs into the driving runtime; v1.0 audible-alert enums and priorities
require separate validation before any substitution.
"""
import argparse
import hashlib
import io
import json
import math
import struct
from pathlib import Path
import wave

STABLE_COMMIT = "bfcd2ec602a6d97a532ade0d3c844ff18ba61944"
ASSETS = {
  "engage.wav": "8d08b7b89e8838ba2ae8eae4ac1afd432fe3e5b3",
  "disengage.wav": "06a7d531d83e3a6576e809900e0928d363560377",
  "refuse.wav": "0799e6bad18b4f6e252cee5527ec34e5f90ee466",
  "prompt.wav": "bfc12515ffcd946f54ba7b8ca448da3464147bca",
  "steering_unavailable.wav": "0799e6bad18b4f6e252cee5527ec34e5f90ee466",
  "steering_limit.wav": "fcc3154d9c7da4ce7bee53dad45a3627d639ad8d",
  "warning_soft.wav": "fcc3154d9c7da4ce7bee53dad45a3627d639ad8d",
  "warning_immediate.wav": "0824a5a0f001e916b574abd294e693c2ffdb5c97",
  "prompt_distracted.wav": "af80135a208f2a5907eb672b30dc3810128292b3",
  "green_light.wav": "e7e6fddfd6943d5f44da7da32095925732145565",
  "prompt_single_low.wav": "1fb94ec455d1c986037e0d859d4b7dbf62ed271e",
  "prompt_single_high.wav": "83fe791b543142d9451baaa8d87ba1d863894b6c",
  "lane_departure.wav": "d7dd223dca84c18f1221dac913995a77a4448f0f",
  "lead_departure.wav": "e7e6fddfd6943d5f44da7da32095925732145565",
}


# v1.0 soundd requires mono 16-bit PCM at 48 kHz. A matching format
# does not establish audibility, alert semantics, timing, or safety approval.
DIRECT_REVIEW = {"engage.wav", "disengage.wav", "refuse.wav"}
ADVISORY_ONLY = {"green_light.wav", "lead_departure.wav"}


def compatibility(name, wav, frames):
  compatible = (wav.getnchannels() == 1 and wav.getsampwidth() == 2
                and wav.getframerate() == 48000 and wav.getcomptype() == "NONE")
  peak = rms = None
  if wav.getsampwidth() == 2:
    samples = [value / 32768 for (value,) in struct.iter_unpack("<h", frames)]
    if samples:
      peak = round(max(abs(v) for v in samples), 5)
      rms = round(math.sqrt(sum(v * v for v in samples) / len(samples)), 5)
  if name in DIRECT_REVIEW:
    disposition = "direct-name candidate; bench validation required"
  elif name in ADVISORY_ONLY:
    disposition = "offline advisory only; no runtime event mapping"
  else:
    disposition = "retain upstream alert mapping; semantics and priority review required"
  return {"v1_pcm_compatible": compatible, "sample_width_bytes": wav.getsampwidth(),
          "peak_normalized": peak, "rms_normalized": rms, "disposition": disposition,
          "runtime_approved": False}


def verify(source):
  verified, metadata = {}, []
  for name, expected in ASSETS.items():
    path = source / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 10 * 1024**2:
      raise ValueError(f"Invalid source asset: {name}")
    data = path.read_bytes()
    header = f"blob {len(data)}".encode() + bytes([0])
    if hashlib.sha1(header + data).hexdigest() != expected:
      raise ValueError(f"Pinned Stable hash mismatch: {name}")
    with wave.open(io.BytesIO(data), "rb") as wav:
      rate, count = wav.getframerate(), wav.getnframes()
      if rate <= 0 or count <= 0 or wav.getnchannels() not in (1, 2) or wav.getsampwidth() not in (1, 2, 3, 4):
        raise ValueError(f"Invalid WAV metadata: {name}")
      frames = wav.readframes(count)
      if len(frames) != count * wav.getnchannels() * wav.getsampwidth():
        raise ValueError(f"Truncated WAV: {name}")
      metadata.append({"name": name, "git_blob": expected, "sha256": hashlib.sha256(data).hexdigest(),
                       "sample_rate": rate, "channels": wav.getnchannels(), "seconds": round(count / rate, 3),
                       **compatibility(name, wav, frames)})
    verified[name] = data
  return verified, metadata


class BenchVector(list):
  """Minimal numeric stand-in for soundd's numpy buffer operations."""
  @property
  def shape(self):
    return (len(self),)

  def astype(self, _dtype):
    return BenchVector(float(v) for v in self)

  def __truediv__(self, factor):
    return BenchVector(v / factor for v in self)

  def __mul__(self, factor):
    return BenchVector(v * factor for v in self)


def software_bench(source, verified):
  """Exercise upstream soundd load/transition/buffer methods in isolation.

  Use exact three direct-name ACpilot candidates and distinguishable synthetic
  samples for all other alerts. No audio device, imports of vehicle modules,
  file replacements in the checkout, or production sound mapping changes.
  """
  import ast
  import tempfile
  from types import SimpleNamespace as NS

  tree = ast.parse(source.read_text())
  selected = []
  fields = {"SAMPLE_RATE", "MAX_VOLUME", "MIN_VOLUME", "CRITICAL_MAX", "DM_CRITICAL_MAX", "sound_list", "critical_max_sounds"}
  methods = {"load_sounds", "get_sound_data", "update_alert"}
  for node in tree.body:
    target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None
    if isinstance(target, ast.Name) and target.id in fields:
      selected.append(node)
    if isinstance(node, ast.ClassDef) and node.name == "Soundd":
      node.body = [m for m in node.body if isinstance(m, ast.FunctionDef) and m.name in methods]
      assert {m.name for m in node.body} == methods
      selected.append(node)
  assert len(selected) == len(fields) + 1
  alert = NS(none=0, engage=1, disengage=2, refuse=3, warningSoft=4, warningImmediateSystem=5,
             prompt=6, promptRepeat=7, promptDistracted=8, preAlert=9, complete=10, warningImmediateUser=11)
  np = NS(ndarray=BenchVector, int16=int, float32=float,
          frombuffer=lambda data, dtype: BenchVector(v for (v,) in struct.iter_unpack("<h", data)),
          zeros=lambda n, dtype: BenchVector([0.0] * n))
  ns = {"AudibleAlert": alert, "np": np, "wave": wave, "time": NS(monotonic=lambda: 100.0)}
  exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), str(source), "exec"), ns)
  sound_list = ns["sound_list"]
  assert ns["SAMPLE_RATE"] == 48000
  assert {sound_list[getattr(alert, name)][0] for name in ("engage", "disengage", "refuse")} == DIRECT_REVIEW
  checks = 0
  with tempfile.TemporaryDirectory(prefix="acpilot-sound-bench-") as tmp:
    asset_dir = Path(tmp) / "openpilot/selfdrive/assets/sounds"
    asset_dir.mkdir(parents=True)
    for i, name in enumerate(sorted({entry[0] for entry in sound_list.values()})):
      path = asset_dir / name
      if name in DIRECT_REVIEW:
        path.write_bytes(verified[name])
      else:
        with wave.open(str(path), "wb") as w:
          w.setnchannels(1)
          w.setsampwidth(2)
          w.setframerate(48000)
          w.writeframes(struct.pack("<hhhh", 1000 + i, -1000 - i, 1000 + i, -1000 - i))
    ns["BASEDIR"] = tmp
    player = ns["Soundd"]()
    player.load_sounds()
    assert len(player.loaded_sounds) == len(sound_list)
    checks += 1
    for name in ("engage", "disengage", "refuse"):
      key = getattr(alert, name)
      player.current_alert = player.current_sound = alert.none
      player.current_sound_frame = 0
      player.current_volume = 1.0
      player.pending_stop = False
      player.update_alert(key)
      frames = len(player.loaded_sounds[key])
      data = player.get_sound_data(frames + 16)
      assert frames > 0 and data[:frames] == player.loaded_sounds[key] and any(data[:frames])
      assert data[frames:] == [0.0] * 16
      checks += 1
      for critical in (alert.warningImmediateSystem, alert.warningImmediateUser, alert.warningSoft):
        player.current_alert = player.current_sound = alert.none
        player.current_sound_frame = 0
        player.update_alert(key)
        player.get_sound_data(8)
        player.update_alert(critical)
        assert player.current_alert == critical and player.current_sound_frame == 0
        # BenchVector multiplication means gain; repeat the sample sequence explicitly.
        expected = list(player.loaded_sounds[critical]) * 3
        assert player.get_sound_data(len(expected)) == expected
        assert player.ramp_start_time == 100.0
        checks += 1
    assert ns["critical_max_sounds"] == {alert.warningSoft: ns["CRITICAL_MAX"],
      alert.warningImmediateSystem: ns["CRITICAL_MAX"], alert.warningImmediateUser: ns["DM_CRITICAL_MAX"]}
    assert all(sound_list[k][1] is None for k in ns["critical_max_sounds"])
    checks += 1
  print(f"Software sound bench: {checks} checks passed; 3 exact candidate tones; other samples synthetic; no physical playback")


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--source", type=Path, required=True)
  parser.add_argument("--output", type=Path, required=True, help="New offline preview directory, not an installed sound folder")
  args = parser.parse_args()
  verified, metadata = verify(args.source)
  software_bench(Path(__file__).resolve().parents[1] / "openpilot/selfdrive/ui/soundd.py", verified)
  args.output.mkdir(parents=True, exist_ok=False)
  for name, data in verified.items():
    (args.output / name).write_bytes(data)
  (args.output / "manifest.json").write_text(json.dumps({"source_commit": STABLE_COMMIT,
    "use": "offline preview only; not approved for deployment", "assets": metadata}, indent=2) + "\n")
  print(f"Verified {len(verified)} exact Stable WAV assets for offline preview")
  for item in metadata:
    print(f"{item['name']}: PCM compatible={item['v1_pcm_compatible']}; peak={item['peak_normalized']}; duration={item['seconds']}s; {item['disposition']}")


if __name__ == "__main__":
  main()
