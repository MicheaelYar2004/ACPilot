"""ACpilot Dynamic Coasting research: local v1.0 route replay only.

No live subscription, CAN access, parameter writes, alerts, or actuation.
A predicted stop is NOT a detected red light; stock AEB reporting does not
verify CMBS health. Candidate labels are exploratory and never drive control.
"""
import argparse
import json
import math
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

STREAMS = ("carState", "radarState", "modelV2")
FRESH_NS = 200_000_000
SUSTAIN_NS = 500_000_000
MAX_GAP_NS = 250_000_000


def finite(x):
  return round(x, 3) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def classify(car, radar, model):
  speed = finite(car.vEgo)
  velocity = model.velocity
  if speed is None or speed < 0 or len(velocity.t) != len(velocity.x) or len(velocity.t) < 2:
    return None
  points = list(zip(velocity.t, velocity.x, strict=True))
  if any(finite(t) is None or finite(v) is None for t, v in points):
    return None
  if any(b[0] <= a[0] for a, b in zip(points, points[1:])):
    return None
  future = [v for t, v in points if 2 <= t <= 6]
  if len(future) < 2:
    return None
  lead = radar.leadOne
  # Upstream 1.0 LeadData uses present, not the legacy status field.
  distance, relative, accel = (finite(lead.dRel), finite(lead.vRel), finite(lead.aLeadK)) if lead.present else (None, None, None)
  if lead.present and (distance is None or distance <= 0 or relative is None or accel is None):
    return None
  flags = []
  if speed >= 3 and any(max(a, b) <= 1 for a, b in zip(future, future[1:])):
    flags.append("predicted_stop")
  if speed >= 3 and lead.present and distance <= 120:
    if accel <= -0.8:
      flags.append("lead_slowing")
    if relative <= -2:
      flags.append("closing_gap")
  return {"candidates": flags, "speed_mps": speed, "min_predicted_mps": round(min(future), 3),
          "lead_m": distance, "relative_mps": relative, "lead_accel_mps2": accel,
          "lead_radar_associated": bool(lead.radar) if lead.present else None,
          "cruise_enabled": bool(car.cruiseState.enabled), "brake_pressed": bool(car.brakePressed),
          "gas_pressed": bool(car.gasPressed), "stock_aeb_reported": bool(car.stockAeb),
          "accel_mps2": finite(getattr(car, "aEgo", None)),
          "steering_deg": finite(getattr(car, "steeringAngleDeg", None)),
          "steering_torque_native": finite(getattr(car, "steeringTorque", None))}


def observe(samples):
  latest, since = {}, {}
  origin = previous = None
  for stamp, name, value in samples:
    if name not in STREAMS:
      continue
    if stamp <= 0:
      latest.pop(name, None)
      continue
    origin = stamp if origin is None else origin
    latest[name] = stamp, value
    if name != "modelV2":
      continue
    if previous is not None and (stamp <= previous or stamp - previous > MAX_GAP_NS):
      since.clear()
    previous = stamp
    fresh = all(k in latest and latest[k][1] is not None and 0 <= stamp - latest[k][0] <= FRESH_NS for k in STREAMS)
    try:
      row = classify(*(latest[k][1] for k in STREAMS)) if fresh else None
    except (AttributeError, TypeError, ValueError):
      row = None
    if row is None:
      since.clear()
      row = {"status": "missing_or_invalid_data", "candidates": [], "sustained": []}
    else:
      since = {flag: since.get(flag, stamp) for flag in row["candidates"]}
      row.update(status="observing", sustained=[flag for flag, start in since.items() if stamp - start >= SUSTAIN_NS])
    yield {"mono_ns": stamp, "seconds": round((stamp - origin) / 1e9, 3), **row}


def replay(path):
  from openpilot.tools.lib.logreader import LogReader
  path = path.resolve(strict=True)
  if not path.is_file():
    raise ValueError("A local route log file is required")
  for message in LogReader(str(path), sort_by_time=True, only_union_types=True):
    name = message.which()
    if name in STREAMS:
      yield message.logMonoTime, name, getattr(message, name) if message.valid else None


class ObserverTests(unittest.TestCase):
  @staticmethod
  def frames(*, stop=False, lead=False, stale=False, gap=False, invalid=False):
    for i in range(13):
      stamp = 1_000_000_000 + i * 50_000_000 + (500_000_000 if gap and i >= 6 else 0)
      car = NS(vEgo=15, cruiseState=NS(enabled=True), brakePressed=False, gasPressed=False, stockAeb=False)
      target = NS(present=lead, dRel=45, vRel=-3, aLeadK=-1, radar=False)
      model = NS(velocity=NS(t=[0, 2, 4, 5], x=[15, 10, 0.5, 0] if stop else [15]*4))
      if invalid:
        model.velocity.x[2] = float("nan")
      yield stamp, "carState", car
      yield stamp - (400_000_000 if stale else 0), "radarState", NS(leadOne=target)
      yield stamp, "modelV2", model

  def test_no_action_or_candidate(self):
    row = list(observe(self.frames()))[-1]
    self.assertEqual(row["sustained"], [])
    self.assertNotIn("command", row)
    self.assertIsNone(row["lead_radar_associated"])

  def test_predicted_stop(self):
    self.assertEqual(list(observe(self.frames(stop=True)))[-1]["sustained"], ["predicted_stop"])

  def test_vision_only_lead(self):
    row = list(observe(self.frames(lead=True)))[-1]
    self.assertEqual(row["sustained"], ["lead_slowing", "closing_gap"])
    self.assertIs(row["lead_radar_associated"], False)

  def test_stale_and_nonfinite_input(self):
    for frames in (self.frames(stop=True, stale=True), self.frames(invalid=True)):
      self.assertEqual(list(observe(frames))[-1]["status"], "missing_or_invalid_data")

  def test_gap_resets_sustained_candidate(self):
    self.assertTrue(all(not row["sustained"] for row in observe(self.frames(stop=True, gap=True))))


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  group = parser.add_mutually_exclusive_group(required=True)
  group.add_argument("--self-test", action="store_true")
  group.add_argument("--replay", type=Path, help="Local rlog or qlog file; no remote routes")
  args = parser.parse_args()
  if args.self_test:
    unittest.main(argv=[__file__], verbosity=2)
  else:
    for row in observe(replay(args.replay)):
      print(json.dumps(row, allow_nan=False))


if __name__ == "__main__":
  main()
