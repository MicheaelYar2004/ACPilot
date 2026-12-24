"""Dynamic Coasting observation only. Run in the ACpilot environment from the repo root.

  python -m tools.dynamic_coasting --self-test
  python -m tools.dynamic_coasting --replay /path/to/rlog.zst > observation.jsonl
  python -m tools.dynamic_coasting --live > observation.jsonl

Prefer full local rlogs. Live mode is an opt-in, separate subscriber, stopped with
Ctrl-C. No manager integration, device settings, control messages or driver alerts.
Review offline against video. Seconds are relative to the first input sample.
A predicted stop does not identify a red light. Lead estimates can be wrong.
Cruise enabled does not identify the controller. stockAeb is an intervention
report, not a CMBS health check. Thresholds are for exploratory labeling only.
"""
import argparse
import json
import math
import sys
from pathlib import Path

STREAMS = ("carState", "radarState", "modelV2")


def live():
  import cereal.messaging as messaging

  sm = messaging.SubMaster(list(STREAMS), poll="modelV2")
  while True:
    sm.update(250)
    if sm.updated["modelV2"]:
      for name in STREAMS:
        yield sm.logMonoTime[name], name, sm[name] if sm.valid[name] and sm.alive[name] else None


def replay(path):
  from openpilot.tools.lib.logreader import LogReader

  for msg in LogReader(str(path.resolve(strict=True)), sort_by_time=True, only_union_types=True):
    name = msg.which()
    if name in STREAMS:
      yield msg.logMonoTime, name, getattr(msg, name) if msg.valid else None


def classify(car, radar, model):
  speed = car.vEgo
  vel = model.velocity
  if not math.isfinite(speed) or len(vel.t) != len(vel.x) or len(vel.t) < 2:
    return None
  points = list(zip(vel.t, vel.x, strict=True))
  if any(not math.isfinite(t) or not math.isfinite(v) for t, v in points):
    return None
  if any(b[0] <= a[0] for a, b in zip(points, points[1:])):
    return None
  future = [v for t, v in points if 2 <= t <= 6]
  if len(future) < 2:
    return None

  lead = radar.leadOne
  if lead.status and (not all(map(math.isfinite, (lead.dRel, lead.vRel, lead.aLeadK))) or lead.dRel <= 0):
    return None
  # Keep candidates independent of ACC so manual driving can be compared too.
  flags = []
  if speed >= 3 and any(max(a, b) <= 1.0 for a, b in zip(future, future[1:])):
    flags.append("predicted_stop")
  if speed >= 3 and lead.status and lead.dRel <= 120:
    if lead.aLeadK <= -0.8:
      flags.append("lead_slowing")
    if lead.vRel <= -2:
      flags.append("closing_gap")
  return {"candidates": flags, "speed_mps": round(speed, 2), "min_predicted_mps": round(min(future), 2),
          "lead_m": round(lead.dRel, 2) if lead.status else None,
          "relative_mps": round(lead.vRel, 2) if lead.status else None,
          "lead_accel_mps2": round(lead.aLeadK, 2) if lead.status else None,
          "cruise_enabled": car.cruiseState.enabled, "brake_pressed": car.brakePressed,
          "gas_pressed": car.gasPressed, "stock_aeb_reported": car.stockAeb}


def observe(samples):
  latest = {}
  origin = previous = last_output = last_state = None
  since = {}
  for stamp, name, data in samples:
    if stamp <= 0:
      latest.pop(name, None)
      continue
    if origin is None:
      origin = stamp
    latest[name] = (stamp, data)
    if name != "modelV2":
      continue
    if previous is not None and (stamp <= previous or stamp - previous > 250_000_000):
      since.clear()
      last_state = None
    previous = stamp
    valid = all(k in latest and latest[k][1] is not None and abs(stamp - latest[k][0]) <= 200_000_000 for k in STREAMS)
    row = classify(*(latest[k][1] for k in STREAMS)) if valid else None
    if row is None:
      since.clear()
      row = {"status": "missing_or_invalid_data"}
      state = ("invalid",)
    else:
      since = {key: since.get(key, stamp) for key in row["candidates"]}
      row["sustained"] = [key for key, start in since.items() if stamp - start >= 500_000_000]
      row["status"] = "observing"
      state = (tuple(row["sustained"]), row["cruise_enabled"], row["brake_pressed"],
               row["gas_pressed"], row["stock_aeb_reported"])
    # One heartbeat per second, plus transitions. No persistent device writes.
    if state != last_state or last_output is None or stamp - last_output >= 1_000_000_000:
      yield {"mono_ns": stamp, "seconds": round((stamp - origin) / 1e9, 3), **row}
      last_state, last_output = state, stamp


def self_test():
  from types import SimpleNamespace as Obj

  def frames(stop=False, lead=False, stale=False, gap=False):
    for i in range(13):
      stamp = 1_000_000_000 + i * 50_000_000 + (500_000_000 if gap and i >= 6 else 0)
      car = Obj(vEgo=15, cruiseState=Obj(enabled=True), brakePressed=False, gasPressed=False, stockAeb=False)
      yield stamp, "carState", car
      target = Obj(status=lead, dRel=45, vRel=-3, aLeadK=-1)
      yield stamp - (400_000_000 if stale else 0), "radarState", Obj(leadOne=target)
      yield stamp, "modelV2", Obj(velocity=Obj(t=[0, 2, 4, 5], x=[15, 10, 0.5, 0] if stop else [15]*4))

  assert list(observe(frames()))[-1]["sustained"] == []
  assert list(observe(frames(stop=True)))[-1]["sustained"] == ["predicted_stop"]
  assert list(observe(frames(lead=True)))[-1]["sustained"] == ["lead_slowing", "closing_gap"]
  assert len(list(observe(frames(True, True)))[-1]["sustained"]) == 3
  assert list(observe(frames(True, stale=True)))[-1]["status"] == "missing_or_invalid_data"
  assert not any(row["sustained"] for row in observe(frames(True, gap=True)))
  samples = list(frames(True))
  samples[-1][2].velocity.x[2] = float("nan")
  assert list(observe(samples))[-1]["status"] == "missing_or_invalid_data"
  print("Observation self-test passed", file=sys.stderr)


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  mode = parser.add_mutually_exclusive_group(required=True)
  mode.add_argument("--live", action="store_true")
  mode.add_argument("--replay", type=Path)
  mode.add_argument("--self-test", action="store_true")
  args = parser.parse_args()
  if args.self_test:
    self_test()
    return
  count = 0
  for row in observe(live() if args.live else replay(args.replay)):
    print(json.dumps(row, allow_nan=False), flush=True)
    count += 1
  if not count:
    parser.error("No model samples found. Use a full local rlog.")


if __name__ == "__main__":
  try:
    main()
  except KeyboardInterrupt:
    pass
