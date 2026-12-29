"""Hardware-independent tests of the actual native diagnostics data model."""
import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "openpilot/selfdrive/ui/mici/layouts/settings"
spec = importlib.util.spec_from_file_location("acpilot_diagnostics", SETTINGS / "acpilot_diagnostics.py")
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


class SM(dict):
  def __init__(self, messages):
    super().__init__(messages)
    self.recv_frame = dict.fromkeys(messages, 1)
    self.recv_time = dict.fromkeys(messages, 99.9)
    self.alive = dict.fromkeys(messages, True)
    self.valid = dict.fromkeys(messages, True)


class DiagnosticsTests(unittest.TestCase):
  def setUp(self):
    self.car = NS(vEgo=10.0, gearShifter="drive", brakePressed=False, gasPressed=False,
                  cruiseState=NS(enabled=True, speed=20.0), stockAeb=False,
                  steeringAngleDeg=4.5, steeringTorque=90.0, steeringPressed=False,
                  steerFaultTemporary=False, steerFaultPermanent=False)
    self.cp = NS(openpilotLongitudinalControl=False, enableBsm=True, radarUnavailable=True, minSteerSpeed=18.0)
    self.lead = NS(present=True, radar=False)
    self.panda = NS(pandaType="tres", ignitionCan=False, heartbeatLost=False, faultStatus="none", faults=[])
    self.sm = SM({"carState": self.car, "carParams": self.cp, "radarState": NS(leadOne=self.lead),
                  "pandaStates": [self.panda], "managerState": NS(processes=[
                    NS(name="loggerd", running=True, shouldBeRunning=True),
                    NS(name="uploader", running=False, shouldBeRunning=False),
                    NS(name="modeld", running=False, shouldBeRunning=True)]),
                  "deviceState": NS(freeSpacePercent=75.0, memoryUsagePercent=35, thermalStatus="ok"),
                  "carControl": NS(latActive=True, longActive=False),
                  "carOutput": NS(actuatorsOutput=NS(torque=0.3))})

  def snap(self):
    return d.snapshot(self.sm, 100.0)

  def test_missing_stale_and_invalid_never_become_good(self):
    self.assertEqual(d.topic_state(self.sm, "missing", 100), d.UNKNOWN)
    self.sm.recv_frame["carState"] = 0
    self.assertEqual(self.snap()["speed"], d.UNKNOWN)
    self.sm.recv_frame["carState"] = 1
    self.sm.recv_time["carState"] = 90
    self.assertEqual(self.snap()["speed"], d.UNKNOWN)
    self.sm.recv_time["carState"] = 99.9
    self.sm.valid["carState"] = False
    self.assertEqual(self.snap()["aeb"], d.UNKNOWN)

  def test_factory_acc_config_not_aeb_health(self):
    row = self.snap()
    self.assertEqual(row["cruise"], "Enabled reported")
    self.assertEqual(row["long_config"], "Stock configured")
    self.assertEqual(row["aeb"], "Not reported")
    self.car.stockAeb = True
    self.assertEqual(self.snap()["aeb"], "Intervention reported")

  def test_radar_source_not_inferred_from_configuration(self):
    row = self.snap()
    self.assertEqual(row["radar_config"], "Unavailable")
    self.assertEqual(row["lead"], "Vision-only")
    self.lead.radar = True
    self.assertEqual(self.snap()["lead"], "Radar-associated")
    self.lead.present = False
    self.assertEqual(self.snap()["lead"], "No lead reported")

  def test_steering_reports_read_only(self):
    row = self.snap()
    self.assertEqual(row["steering_angle"], "4.5 deg")
    self.assertEqual(row["steering_torque"], "90.0 native units")
    self.assertEqual(row["lat_active"], "Reported active")
    self.car.steerFaultTemporary = True
    self.assertEqual(self.snap()["steer_fault"], "Temporary reported")
    self.car.steerFaultPermanent = True
    self.assertEqual(self.snap()["steer_fault"], "Permanent reported")

  def test_process_expected_idle_and_missing(self):
    row = self.snap()
    self.assertEqual(row["processes"], "1/2 running")
    self.assertEqual(row["loggerd"], "Running")
    self.assertEqual(row["uploader"], "Idle by design")
    self.assertEqual(d.process_state(self.sm["managerState"], "modeld"), "Expected / stopped")
    self.assertEqual(d.process_state(self.sm["managerState"], "missing"), d.UNKNOWN)

  def test_panda_fault_is_report_not_certificate(self):
    self.assertEqual(self.snap()["panda_fault"], "None reported")
    self.panda.heartbeatLost = True
    self.assertEqual(self.snap()["panda_fault"], "Fault reported")
    self.panda.pandaType = "unknown"
    self.assertEqual(self.snap()["panda_fault"], d.UNKNOWN)

  def test_nonfinite_and_out_of_range_values(self):
    self.car.vEgo = float("nan")
    self.sm["deviceState"].freeSpacePercent = 101
    self.assertEqual(self.snap()["speed"], d.UNKNOWN)
    self.assertEqual(self.snap()["storage"], d.UNKNOWN)
    self.assertEqual(d.flag(1, "yes", "no"), d.UNKNOWN)

  def test_native_pages_only_reference_snapshot_keys(self):
    row = self.snap()
    self.assertEqual(set(d.PAGES), {"system", "vehicle", "steering", "acc", "ai", "logs", "coasting", "channel"})
    for page, cards in d.PAGES.items():
      for _, key in cards:
        self.assertIn(key, row, (page, key))
    self.assertEqual(row["coast_mode"], "Offline replay only")
    self.assertEqual(row["ai_mode"], "Read-only / no AI control")

  def parked(self):
    self.car.vEgo = 0
    self.car.gearShifter = "park"
    self.car.cruiseState.enabled = False
    self.panda.ignitionLine = False
    self.panda.controlsAllowed = False
    self.sm["deviceState"].started = False
    self.sm["selfdriveState"] = NS(enabled=False, active=False, state="disabled")
    for record, value in ((self.sm.recv_frame, 1), (self.sm.recv_time, 99.9), (self.sm.alive, True), (self.sm.valid, True)):
      record["selfdriveState"] = value

  def test_park_evidence_never_unlocks_channel(self):
    self.parked()
    result = self.snap()
    self.assertEqual(result["park_evidence"], "Park evidence observed; still locked")
    self.assertEqual(result["channel_gate"], "Locked: bench and recovery pending")

  def test_each_parked_gate_fails_closed(self):
    for target, key, bad in ((self.car, "vEgo", 1), (self.car, "vEgo", float("nan")),
                             (self.car, "gearShifter", "neutral"), (self.car.cruiseState, "enabled", True),
                             (self.panda, "ignitionLine", True), (self.panda, "ignitionCan", True),
                             (self.panda, "controlsAllowed", True), (self.panda, "heartbeatLost", True),
                             (self.panda, "pandaType", "unknown"), (self.sm["deviceState"], "started", True)):
      self.parked()
      old = getattr(target, key)
      setattr(target, key, bad)
      self.assertTrue(self.snap()["park_evidence"].startswith("Locked:"), key)
      setattr(target, key, old)
    for key, bad in (("enabled", True), ("active", True), ("state", "overriding")):
      self.parked()
      setattr(self.sm["selfdriveState"], key, bad)
      self.assertTrue(self.snap()["park_evidence"].startswith("Locked:"), key)

  def test_parked_telemetry_drop_or_staleness_locks(self):
    for topic in ("carState", "pandaStates", "deviceState", "selfdriveState"):
      self.parked()
      old = self.sm.recv_time[topic]
      self.sm.recv_time[topic] = 95
      self.assertEqual(self.snap()["park_evidence"], "Locked: missing/stale evidence")
      self.sm.recv_time[topic] = old
      self.sm.valid[topic] = False
      self.assertEqual(self.snap()["park_evidence"], "Locked: missing/stale evidence")
      self.sm.valid[topic] = True
    self.parked()
    self.sm["pandaStates"] = []
    self.assertTrue(self.snap()["park_evidence"].startswith("Locked:"))

  def test_runtime_observer_start_rate_limit_and_end(self):
    observer = d.RuntimeObservation()
    self.assertEqual(observer.report()["observer_state"], "No session")
    self.sm["modelV2"] = NS()
    for record, val in ((self.sm.recv_frame, 1), (self.sm.recv_time, 99.9), (self.sm.alive, True), (self.sm.valid, True)):
      record["modelV2"] = val
    def tick(now, started=True, fresh=True, seen=True):
      if fresh:
        for topic in ("carState", "modelV2", "radarState"):
          self.sm.recv_time[topic] = now - 0.1
      observer.update(self.sm, started, now, lambda _: seen)
    tick(100, seen=False)
    tick(100.1)
    self.assertEqual(observer.report()["observer_samples"], "1")
    self.assertEqual(observer.report()["observer_missing"], "1")
    tick(100.6)
    self.assertEqual(observer.report()["observer_vision"], "1")
    self.lead.radar = True
    tick(101.2)
    self.assertEqual(observer.report()["observer_radar"], "1")
    self.lead.present = False
    tick(101.8)
    self.assertEqual(observer.report()["observer_no_lead"], "1")
    tick(102.4, fresh=False)
    self.assertEqual(observer.report()["observer_missing"], "2")
    tick(103, started=False)
    self.assertEqual(observer.report()["observer_state"], "Last session")
    self.assertEqual(observer.report()["observer_samples"], "5")
    self.assertEqual(d.snapshot(self.sm, 103, observer)["observer_samples"], "5")
    tick(104, started=False)
    self.assertEqual(observer.report()["observer_samples"], "5")
    tick(105)
    self.assertEqual(observer.report()["observer_state"], "Live session")
    self.assertEqual(observer.report()["observer_samples"], "1")
    self.assertEqual(observer.report()["observer_missing"], "0")

  def test_periodic_and_final_log_payloads(self):
    observer = d.RuntimeObservation()
    observer.update(self.sm, True, 100.0, lambda _: False)
    self.assertIsNone(observer.take_log_report(100.0))
    self.assertIsNone(observer.take_log_report(129.99))
    observer.update(self.sm, True, 130.0, lambda _: False)
    row = observer.take_log_report(130.0)
    self.assertEqual(row, {"schema": 1, "phase": "periodic", "counts": {
      "samples": 2, "missing": 2, "radar": 0, "vision": 0, "no_lead": 0}})
    row["counts"]["samples"] = 999
    self.assertEqual(observer.report()["observer_samples"], "2")
    self.assertIsNone(observer.take_log_report(130.0))
    observer.update(self.sm, False, 131.0, lambda _: False)
    end = observer.take_log_report(131.0)
    self.assertEqual(end["phase"], "end")
    self.assertEqual(end["counts"]["samples"], 2)
    observer.update(self.sm, False, 132.0, lambda _: False)
    self.assertIsNone(observer.take_log_report(132.0))
    observer.update(self.sm, True, 200.0, lambda _: False)
    self.assertIsNone(observer.take_log_report(200.0))
    self.assertEqual(observer.report()["observer_samples"], "1")

  def test_observer_uses_only_stock_log_event(self):
    tree = ast.parse((ROOT / "openpilot/selfdrive/ui/ui_state.py").read_text())
    events = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr == "event" and n.args and isinstance(n.args[0], ast.Constant)
              and n.args[0].value == "acpilot_observer_summary"]
    self.assertEqual(len(events), 1)
    self.assertIsInstance(events[0].func.value, ast.Name)
    self.assertEqual(events[0].func.value.id, "cloudlog")

  def test_runtime_observer_hook_is_read_only(self):
    tree = ast.parse((ROOT / "openpilot/selfdrive/ui/ui_state.py").read_text())
    hooks = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "update" and isinstance(n.func.value, ast.Attribute)
             and n.func.value.attr == "acpilot_observer"]
    self.assertEqual(len(hooks), 1)
    self.assertEqual(len(hooks[0].args), 4)

  def test_ui_uses_all_pages_without_writes(self):
    tree = ast.parse((SETTINGS / "settings.py").read_text())
    layouts = {node.args[0].value for node in ast.walk(tree) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Name) and node.func.id == "DiagnosticsLayout"
               and node.args and isinstance(node.args[0], ast.Constant)}
    self.assertEqual(layouts, set(d.PAGES))
    diag = ast.parse((SETTINGS / "acpilot_diagnostics.py").read_text())
    forbidden = {"put", "put_bool", "send", "publish", "subprocess", "PubMaster"}
    self.assertFalse({node.attr for node in ast.walk(diag) if isinstance(node, ast.Attribute)} & forbidden)


if __name__ == "__main__":
  unittest.main(verbosity=2)
