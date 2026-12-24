"""Dynamic Coasting observation only. Run in the ACpilot environment from the repo root.

  python -m tools.dynamic_coasting --self-test
  python -m tools.dynamic_coasting --replay /path/to/rlog.zst > observation.jsonl
  python -m tools.dynamic_coasting --live > observation.jsonl
  python -m tools.dynamic_coasting --extract /path/to/qlog.zst > drive.jsonl

The device manager runs --record on road, independent of engagement. Files in
/data/acpilot/dynamic_coasting are retained locally (16 chunks of up to 8 MiB).
Matching observations are also included in comma qlog uploads when available.
Manual --live still writes to stdout. No control messages or driver alerts.
Review offline against video. Seconds are relative to the first input sample.
A predicted stop does not identify a red light. Lead estimates can be wrong.
Cruise enabled does not identify the controller. stockAeb is an intervention
report, not a CMBS health check. Thresholds are for exploratory labeling only.
Extra signals are diagnostic only. Null means unavailable or stale. The MDX
decoder waits for carParams (up to 50 seconds). HUD distance has unknown units
and is not a radar track. Brake requests are not measured brake pressure.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

STREAMS = ("carState", "radarState", "modelV2")
AUX = ("carParams", "liveTracks")
MDX = "ACURA_MDX_4G"


def finite(value):
  return round(value, 3) if value is not None and math.isfinite(value) else None


class Sensors:
  """Consume existing streams only. No vehicle queries, commands or configuration writes."""
  def __init__(self):
    self.cp = self.parser = self.tracks = None
    self.cp_time = self.track_time = self.can_time = 0
    self.decoder = "waiting_for_car_params"

  def update(self, stamp, name, data):
    if name == "liveTracks":
      self.tracks = len(data.points) if data is not None else None
      self.track_time = stamp
    elif name == "carParams":
      self.cp, self.cp_time = data, stamp
      self.can_time = 0
      self.parser = None
      self.decoder = "unavailable"
      if data is None or data.carFingerprint != MDX or data.openpilotLongitudinalControl or not data.safetyConfigs:
        return
      try:
        from opendbc.can import CANParser
        from opendbc.car.honda.hondacan import CanBus

        names = ("WHEEL_SPEEDS", "ACC_CONTROL", "RADAR_HUD")
        self.parser = CANParser("honda_common_canfd_generated", [(key, 0) for key in names], CanBus(data).pt)
        self.decoder = "ready"
      except (ImportError, KeyError, RuntimeError, ValueError, OSError, AssertionError, AttributeError):
        self.decoder = "decoder_unavailable"
    elif name == "can" and self.parser is not None:
      if data is None or stamp < self.can_time:
        self.parser = None
        self.decoder = "invalid_can_waiting_for_params"
        return
      self.can_time = stamp
      frames = [(f.address, f.dat, f.src) for f in data if f.src == self.parser.bus and
                f.address in self.parser.addresses and len(f.dat) == 8]
      if frames:
        self.parser.update([(stamp, frames)])

  def snapshot(self, stamp, car, lead):
    cp = self.cp if -200_000_000 <= stamp - self.cp_time <= 65_000_000_000 else None
    bsm = cp.enableBsm if cp is not None else None
    parser = self.parser if cp is not None else None

    def signal(message, key):
      if parser is None:
        return None
      seen = parser.ts_nanos[message].get(key, 0)
      if not seen or abs(stamp - seen) > 200_000_000:
        return None
      return finite(parser.vl[message][key])

    wheels = {}
    for corner in ("FL", "FR", "RL", "RR"):
      kph = signal("WHEEL_SPEEDS", "WHEEL_SPEED_" + corner)
      wheels[corner] = finite(kph / 3.6) if kph is not None and 0 <= kph <= 250 else None
    cruise = car.cruiseState
    speed = finite(getattr(cruise, "speed", None))
    return {
      "acceleration_mps2": finite(getattr(car, "aEgo", None)),
      "steering_deg": finite(getattr(car, "steeringAngleDeg", None)),
      "steering_torque_native": finite(getattr(car, "steeringTorque", None)),
      "left_blinker": getattr(car, "leftBlinker", None), "right_blinker": getattr(car, "rightBlinker", None),
      "blindspot_supported": bsm,
      "left_blindspot": car.leftBlindspot if bsm else None, "right_blindspot": car.rightBlindspot if bsm else None,
      "cruise_set_mps": speed if cruise.enabled and speed and speed > 0 else None,
      "brake_hold": getattr(car, "brakeHoldActive", None),
      "wheel_mps": wheels, "mdx_decoder": self.decoder if cp is not None else "waiting_for_car_params",
      "factory_brake_request": signal("ACC_CONTROL", "BRAKE_REQUEST"),
      "factory_brake_lights": signal("ACC_CONTROL", "BRAKE_LIGHTS"),
      "factory_accel_request_mps2": signal("ACC_CONTROL", "ACCEL_COMMAND"),
      "hud_lead_raw": signal("RADAR_HUD", "HUD_LEAD"),
      "hud_lead_distance_raw": signal("RADAR_HUD", "LEAD_DISTANCE"),
      "radar_unavailable": cp.radarUnavailable if cp is not None else None,
      "openpilot_longitudinal": cp.openpilotLongitudinalControl if cp is not None else None,
      "track_count": self.tracks if abs(stamp - self.track_time) <= 200_000_000 else None,
      "lead_radar_associated": getattr(lead, "radar", None) if lead.status else None,
    }


def live():
  import cereal.messaging as messaging

  can = messaging.sub_sock("can")
  sm = messaging.SubMaster(list(STREAMS + AUX), poll="modelV2")
  while True:
    sm.update(250)
    for name in AUX:
      if sm.updated[name]:
        yield sm.logMonoTime[name], name, sm[name] if sm.valid[name] else None
    for event in messaging.drain_sock(can):
      yield event.logMonoTime, "can", event.can if event.valid else None
    if sm.updated["modelV2"]:
      for name in STREAMS:
        yield sm.logMonoTime[name], name, sm[name] if sm.valid[name] and sm.alive[name] else None


def replay(path):
  from openpilot.tools.lib.logreader import LogReader

  for msg in LogReader(str(path.resolve(strict=True)), sort_by_time=True, only_union_types=True):
    name = msg.which()
    if name in STREAMS + AUX + ("can",):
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
  sensors = Sensors()
  latest = {}
  origin = previous = last_output = last_state = None
  since = {}
  for stamp, name, data in samples:
    if stamp <= 0:
      latest.pop(name, None)
      continue
    if origin is None:
      origin = stamp
    if name not in STREAMS:
      sensors.update(stamp, name, data)
      continue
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
      row.update(sensors.snapshot(stamp, latest["carState"][1], latest["radarState"][1].leadOne))
      state = (row["mdx_decoder"], row["left_blinker"], row["right_blinker"], row["left_blindspot"], row["right_blindspot"],
               row["factory_brake_request"], row["cruise_set_mps"], row["lead_radar_associated"],
               tuple(row["sustained"]), row["cruise_enabled"], row["brake_pressed"],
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
  sensors = Sensors()
  car = samples[0][2]
  car.aEgo, car.steeringTorque, car.steeringAngleDeg = -1.2, 90, 4
  car.leftBlinker, car.rightBlinker = True, False
  car.cruiseState.speed = 22
  lead = Obj(status=True, radar=False)
  sensors.update(1, "liveTracks", Obj(points=[]))
  sensors.cp = Obj(enableBsm=False, radarUnavailable=True, openpilotLongitudinalControl=False)
  row = sensors.snapshot(1, car, lead)
  assert row["acceleration_mps2"] == -1.2 and row["steering_torque_native"] == 90 and row["steering_deg"] == 4
  assert row["left_blinker"] and not row["right_blinker"] and row["cruise_set_mps"] == 22
  assert row["track_count"] == 0 and not row["lead_radar_associated"] and row["left_blindspot"] is None
  assert row["factory_brake_request"] is None and all(v is None for v in row["wheel_mps"].values())
  sensors.cp.enableBsm = True
  car.leftBlindspot, car.rightBlindspot = True, False
  values = {"WHEEL_SPEEDS": {"WHEEL_SPEED_" + k: 36 for k in ("FL", "FR", "RL", "RR")},
            "RADAR_HUD": {"LEAD_DISTANCE": 42}, "ACC_CONTROL": {"BRAKE_REQUEST": 1}}
  sensors.parser = Obj(vl=values, ts_nanos={k: dict.fromkeys(v, 1) for k, v in values.items()})
  row = sensors.snapshot(2, car, lead)
  assert row["left_blindspot"] and not row["right_blindspot"] and row["factory_brake_request"] == 1
  assert row["hud_lead_distance_raw"] == 42 and list(row["wheel_mps"].values()) == [10]*4
  stale = sensors.snapshot(300_000_000, car, lead)
  assert stale["hud_lead_distance_raw"] is None and stale["track_count"] is None and stale["wheel_mps"]["FL"] is None
  print("Observation self-test passed", file=sys.stderr)


OBSERVER_DIR = Path("/data/acpilot/dynamic_coasting")
ROUTE = r"[0-9a-f]{8}--[0-9a-f]{10}"
TAG = b"ACPILOT_OBSERVER_V1\n"


def route_rows(rows):
  from openpilot.common.params import Params

  params = Params()
  route = None
  for row in rows:
    if not route:
      value = params.get("CurrentRoute")
      if isinstance(value, bytes):
        value = value.decode("ascii", errors="ignore")
      if value and re.fullmatch(ROUTE, value):
        route = value
    yield {**row, "_route": route}


def segment_bounds(raw, event):
  """Read only boundary messages. Preserve the original Cap'n Proto frames verbatim."""
  import struct

  offset = 0
  start = end = tail = None
  index = 0
  while offset < len(raw):
    count = 1 + struct.unpack_from("<I", raw, offset)[0]
    if count > 64:
      raise ValueError("Invalid frame")
    words = sum(struct.unpack_from(f"<{count}I", raw, offset + 4))
    stop = offset + (1 + count // 2 + words) * 8
    if stop > len(raw) or not words:
      raise ValueError("Truncated frame")
    if index == 1 or stop == len(raw):
      with event.from_bytes(raw[offset:stop]) as msg:
        if msg.which() != "sentinel":
          raise ValueError("Missing segment boundary")
        kind = str(msg.sentinel.type)
        if index == 1 and kind in ("startOfRoute", "startOfSegment"):
          start = msg.logMonoTime
        if stop == len(raw) and kind in ("endOfRoute", "endOfSegment"):
          end, tail = msg.logMonoTime, offset
    offset = stop
    index += 1
  if start is None or end is None or end <= start:
    raise ValueError("Invalid segment times")
  return start, end, tail


def observer_payload(files, start, end):
  payload = bytearray(TAG)
  for path in files:
    if path.is_symlink() or not path.is_file():
      continue
    with path.open("rb") as source:
      for line in source:
        if not line.endswith(b"\n") or len(line) > 8192:
          continue
        match = re.match(rb'\{"mono_ns": (\d+),', line)
        if match and start <= int(match[1]) < end:
          if len(payload) + len(line) > 2 * 1024**2:
            raise ValueError("Oversized observer segment")
          payload.extend(line)
        elif match and int(match[1]) >= end:
          break
  return bytes(payload) if len(payload) > len(TAG) else None


def qlog_copy(filename, directory=OBSERVER_DIR):
  """Optional in-memory upload copy. No changes to the original or to loggerd."""
  import io

  path = Path(filename)
  match = re.fullmatch(f"({ROUTE})--[0-9]+", path.parent.name)
  if not match or path.name != "qlog.zst":
    return None
  files = sorted(directory.glob(f"drive-{match[1]}-*.jsonl"))
  if not files:
    return None
  import zstandard as zstd
  from cereal import log

  limit = 24 * 1024**2
  with path.open("rb") as source, zstd.ZstdDecompressor().stream_reader(source) as reader:
    raw = reader.read(limit + 1)
  if len(raw) > limit:
    return None
  start, end, tail = segment_bounds(raw, log.Event)
  payload = observer_payload(files, start, end)
  if payload is None:
    return None
  # A single fork-reserved data event at the close of each segment. Each row
  # carries its own model timestamp. Never publish anything on the vehicle bus.
  msg = log.Event.new_message(logMonoTime=end, valid=True, customReservedRawData1=payload)
  dest = io.BytesIO()
  with zstd.ZstdCompressor(level=1).stream_writer(dest, closefd=False) as writer:
    writer.write(memoryview(raw)[:tail])
    writer.write(msg.to_bytes())
    writer.write(memoryview(raw)[tail:])
  if dest.tell() > 25_000_000:
    return None
  dest.seek(0)
  return dest


def extract(paths):
  from openpilot.tools.lib.logreader import LogReader

  count = 0
  for path in paths:
    for msg in LogReader(str(path.resolve(strict=True)), only_union_types=True):
      if msg.which() == "customReservedRawData1" and msg.valid:
        payload = bytes(msg.customReservedRawData1)
        if payload.startswith(TAG):
          for line in payload[len(TAG):].splitlines():
            print(json.dumps(json.loads(line), allow_nan=False))
            count += 1
  return count


def record_rows(rows, directory, *, max_bytes=8 * 1024**2, keep=16):
  """Write private JSONL chunks. Retain only this observer's own recent chunks."""
  import shutil
  import time

  directory.mkdir(parents=True, exist_ok=True)
  output = None
  active_route = None
  try:
    for item in rows:
      row = dict(item)
      route = row.pop("_route", None)
      if not re.fullmatch(ROUTE, route or ""):
        route = None
      data = (json.dumps(row, allow_nan=False) + "\n").encode()
      if len(data) > max_bytes:
        raise ValueError("Oversized observation")
      if output is None or route != active_route or output.tell() + len(data) > max_bytes:
        if output is not None:
          output.close()
        if shutil.disk_usage(directory).free < 1024**3:
          raise OSError("Observer paused: under 1 GiB free")
        files = sorted(directory.glob("drive-*.jsonl"), key=lambda p: (p.stat().st_mtime_ns, p.name))
        for old in files[:max(0, len(files) - keep + 1)]:
          if re.fullmatch(f"drive-(?:{ROUTE}-)?[0-9]+", old.stem) and not old.is_symlink():
            old.unlink()
        active_route = route
        prefix = f"{route}-" if route else ""
        output = (directory / f"drive-{prefix}{time.time_ns()}.jsonl").open("xb", buffering=0)
      output.write(data)
  finally:
    if output is not None:
      output.close()


def record_drive():
  import os
  import time

  os.umask(0o077)
  os.nice(10)
  while True:
    try:
      record_rows(route_rows(observe(live())), OBSERVER_DIR)
    except Exception as exc:
      # Storage and input errors are local to this subscriber. SIGINT still exits.
      print(f"Dynamic Coasting observer paused: {exc}", file=sys.stderr, flush=True)
    time.sleep(30)


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  mode = parser.add_mutually_exclusive_group(required=True)
  mode.add_argument("--record", action="store_true", help="Device manager only: save local observations")
  mode.add_argument("--live", action="store_true")
  mode.add_argument("--replay", type=Path)
  mode.add_argument("--extract", type=Path, nargs="+", help="Extract observer rows from downloaded comma qlogs")
  mode.add_argument("--self-test", action="store_true")
  args = parser.parse_args()
  if args.extract:
    if not extract(args.extract):
      parser.error("No ACpilot observer data in these segments")
    return
  if args.record:
    record_drive()
    return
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
