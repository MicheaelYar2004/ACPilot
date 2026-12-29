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


class LeadDepartureResearch:
  """Offline candidate only; not proof of lead identity, signal phase, or clear road."""
  def __init__(self):
    self.reset()

  def reset(self):
    self.stamp = None
    self.stopped_since = None
    self.baseline = None
    self.armed = False
    self.emitted = False

  def update(self, stamp, row):
    if self.stamp is not None and (stamp <= self.stamp or stamp - self.stamp > MAX_GAP_NS):
      self.reset()
    self.stamp = stamp
    speed, distance, relative = (row.get(k) for k in ("speed_mps", "lead_m", "relative_mps"))
    if (row.get("lead_radar_associated") is not True or speed is None or not 0 <= speed <= 0.2
        or distance is None or not 1 <= distance <= 35 or relative is None
        or row.get("gas_pressed") is not False or row.get("stock_aeb_reported") is not False):
      self.reset()
      return False
    if not self.armed:
      if abs(relative) <= 0.3:
        if self.stopped_since is None:
          self.stopped_since, self.baseline = stamp, distance
        elif abs(distance - self.baseline) > 0.75:
          self.stopped_since, self.baseline = stamp, distance
        elif stamp - self.stopped_since >= 1_000_000_000:
          self.armed = True
      else:
        self.stopped_since, self.baseline = None, None
      return False
    if distance < self.baseline - 0.75 or relative < -0.3:
      self.reset()
      return False
    if not self.emitted and relative >= 0.8 and distance - self.baseline >= 2:
      self.emitted = True
      return True
    return False


def summarize(rows):
  """Shareable counts only: no coordinates, route IDs, VIN, timestamps, or footage."""
  counts = {"frames": 0, "invalid_frames": 0, "radar_associated_frames": 0,
            "vision_only_frames": 0, "lead_departure_candidates": 0, "sustained_frames": {}}
  for row in rows:
    counts["frames"] += 1
    counts["invalid_frames"] += row.get("status") != "observing"
    counts["radar_associated_frames"] += row.get("lead_radar_associated") is True
    counts["vision_only_frames"] += row.get("lead_radar_associated") is False
    counts["lead_departure_candidates"] += row.get("lead_departure_candidate") is True
    for flag in row.get("sustained", []):
      counts["sustained_frames"][flag] = counts["sustained_frames"].get(flag, 0) + 1
  return counts


def observe(samples):
  latest, since = {}, {}
  origin = previous = previous_radar = None
  departure = LeadDepartureResearch()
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
      departure.reset()
      previous_radar = None
    previous = stamp
    fresh = all(k in latest and latest[k][1] is not None and 0 <= stamp - latest[k][0] <= FRESH_NS for k in STREAMS)
    try:
      row = classify(*(latest[k][1] for k in STREAMS)) if fresh else None
    except (AttributeError, TypeError, ValueError):
      row = None
    if row is None:
      since.clear()
      departure.reset()
      previous_radar = None
      row = {"status": "missing_or_invalid_data", "candidates": [], "sustained": []}
    else:
      since = {flag: since.get(flag, stamp) for flag in row["candidates"]}
      row.update(status="observing", sustained=[flag for flag, start in since.items() if stamp - start >= SUSTAIN_NS])
    row["lead_departure_candidate"] = False
    if row["status"] == "observing" and latest["radarState"][0] != previous_radar:
      previous_radar = latest["radarState"][0]
      row["lead_departure_candidate"] = departure.update(previous_radar, row)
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


def parse_logged_summary(record):
  """Extract only schema-validated ACpilot counts from a stock logMessage."""
  if not isinstance(record, str) or len(record) > 65536:
    return None
  try:
    event = json.loads(record).get("msg")
    if not isinstance(event, dict) or event.get("event") != "acpilot_observer_summary":
      return None
    if type(event.get("schema")) is not int or event["schema"] != 1 or event.get("phase") not in ("periodic", "end"):
      return None
    counts = event.get("counts")
    fields = ("samples", "missing", "radar", "vision", "no_lead")
    if not isinstance(counts, dict) or set(counts) != set(fields):
      return None
    if any(type(counts[k]) is not int or not 0 <= counts[k] <= 100_000_000 for k in fields):
      return None
    if counts["samples"] != sum(counts[k] for k in fields[1:]) or counts["samples"] == 0:
      return None
    return {"schema": 1, "phase": event["phase"], "counts": {k: counts[k] for k in fields}}
  except (AttributeError, TypeError, ValueError, RecursionError):
    return None


def logged_summaries(path):
  from openpilot.tools.lib.logreader import LogReader
  path = path.resolve(strict=True)
  if not path.is_file():
    raise ValueError("A local route log file is required")
  for message in LogReader(str(path), sort_by_time=True, only_union_types=True):
    if message.which() == "logMessage" and message.valid:
      summary = parse_logged_summary(message.logMessage)
      if summary is not None:
        yield summary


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


  def test_lead_departure_requires_stationary_history_and_radar(self):
    def row(distance=6, relative=0, **kwargs):
      return dict({"speed_mps": 0, "lead_m": distance, "relative_mps": relative,
                   "lead_radar_associated": True, "gas_pressed": False, "stock_aeb_reported": False}, **kwargs)
    for bad in ({"lead_radar_associated": False}, {"speed_mps": 1}, {"gas_pressed": True}, {"stock_aeb_reported": True}, {"lead_m": None}):
      tracker = LeadDepartureResearch()
      for i in range(11):
        self.assertFalse(tracker.update(1_000_000_000 + i * 100_000_000, row()))
      self.assertFalse(tracker.update(2_100_000_000, row(8.1, 1, **bad)))
    tracker = LeadDepartureResearch()
    self.assertFalse(tracker.update(1_000_000_000, row(9, 1)))
    for i in range(12):
      self.assertFalse(tracker.update(1_100_000_000 + i * 100_000_000, row()))
    self.assertTrue(tracker.update(2_300_000_000, row(8.1, 1)))
    self.assertFalse(tracker.update(2_400_000_000, row(9, 1)))
    self.assertFalse(tracker.update(3_000_000_000, row(10, 1)))

  def test_summary_excludes_route_identifiers(self):
    summary = summarize([{"status": "observing", "lead_radar_associated": True,
                          "lead_departure_candidate": True, "sustained": ["closing_gap"],
                          "mono_ns": 42, "route": "private", "vin": "private"}, {"status": "missing_or_invalid_data"}])
    self.assertEqual(summary, {"frames": 2, "invalid_frames": 1, "radar_associated_frames": 1,
                               "vision_only_frames": 0, "lead_departure_candidates": 1,
                               "sustained_frames": {"closing_gap": 1}})


  def test_logged_summary_parser_privacy_and_validation(self):
    event = {"event": "acpilot_observer_summary", "schema": 1, "phase": "periodic",
             "counts": {"samples": 4, "missing": 1, "radar": 1, "vision": 1, "no_lead": 1},
             "vin": "private"}
    record = json.dumps({"msg": event, "ctx": {"dongle_id": "private"}})
    self.assertEqual(parse_logged_summary(record), {"schema": 1, "phase": "periodic", "counts": event["counts"]})
    for bad in ("bad json", "[]", "null", json.dumps({"msg": "ordinary log"}), json.dumps({"msg": {**event, "phase": "unknown"}}),
                json.dumps({"msg": {**event, "schema": True}}), json.dumps({"msg": {**event, "counts": {**event["counts"], "samples": 5}}}),
                json.dumps({"msg": {**event, "counts": {**event["counts"], "radar": True}}}),
                json.dumps({"msg": {**event, "counts": {**event["counts"], "vin": "private"}}})):
      self.assertIsNone(parse_logged_summary(bad))


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  group = parser.add_mutually_exclusive_group(required=True)
  group.add_argument("--self-test", action="store_true")
  group.add_argument("--replay", type=Path, help="Local rlog or qlog file; no remote routes")
  group.add_argument("--logged-summary", type=Path, help="Extract ACpilot aggregate events from a local rlog")
  parser.add_argument("--summary", action="store_true", help="Privacy-minimized aggregate counts instead of frame rows")
  args = parser.parse_args()
  if args.summary and not args.replay:
    parser.error("--summary requires --replay")
  if args.self_test:
    unittest.main(argv=[__file__], verbosity=2)
  elif args.logged_summary:
    for summary in logged_summaries(args.logged_summary):
      print(json.dumps(summary, allow_nan=False))
  elif args.summary:
    print(json.dumps(summarize(observe(replay(args.replay))), allow_nan=False))
  else:
    for row in observe(replay(args.replay)):
      print(json.dumps(row, allow_nan=False))


if __name__ == "__main__":
  main()
