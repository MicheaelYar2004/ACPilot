"""ACpilot v1.0 migration contract and offline tests. No device or updater writes.

Source: commaai/openpilot v1.0 (8773a6b3f7a92479638e2e97829a10d067f61e27).
Stable remains master. Beta is source only, never a release candidate until
build, bench, safety, updater and recovery validation pass on both channels.
Run: python tools/acpilot_migration.py
"""
from dataclasses import dataclass, replace
from enum import Enum
import re
import unittest


class Channel(Enum):
  STABLE = "master"
  BETA = "beta"


@dataclass(frozen=True)
class ParkEvidence:
  ignition_off: bool = False
  offroad: bool = False
  stationary: bool = False
  disengaged: bool = False
  fresh: bool = False

  @property
  def safe(self):
    return all(value is True for value in vars(self).values())


@dataclass(frozen=True)
class Candidate:
  channel: Channel
  commit: str
  build_verified: bool = False
  hardware_verified: bool = False
  recovery_verified: bool = False
  safety_verified: bool = False
  signature_verified: bool = False

  @property
  def eligible(self):
    return (isinstance(self.channel, Channel)
            and isinstance(self.commit, str)
            and re.fullmatch(r"[0-9a-f]{40}", self.commit) is not None
            and all(value is True for value in (
              self.build_verified, self.hardware_verified, self.recovery_verified,
              self.safety_verified, self.signature_verified)))


@dataclass(frozen=True)
class Selection:
  active: Channel = Channel.STABLE
  pending: Candidate | None = None


def request_channel(state, candidate, evidence, *, confirmed=False):
  """Return a proposed selection only. Does not modify Params or fetch code."""
  if (not evidence.safe or confirmed is not True or not candidate.eligible
      or candidate.channel == state.active or state.pending is not None):
    return state
  return replace(state, pending=candidate)


def acknowledge_boot(state, candidate, evidence, *, healthy=False):
  """Record a confirmed healthy boot in this model, not an installation."""
  if (not evidence.safe or healthy is not True or not candidate.eligible
      or state.pending != candidate):
    return state
  return Selection(active=candidate.channel)


def cancel_pending(state):
  return replace(state, pending=None)


# Menu registry for the future native UI. System Testing deliberately first.
# Items are labels only; they are not wired to the car or device updater.
MENUS = {
  "Driving": ("Green Light Alert", "Lead Departure Alert", "Lane Departure Warning",
              "Factory ACC Status"),
  "Appearance": ("Compass", "Rainbow Path", "Turn Signals", "Blind Spot Indicators",
                 "Torque Bar", "Units", "Display"),
  "System": ("Stable / Beta", "Software Updates", "Recording", "Network", "About"),
  "Diagnostics": ("System Testing", "Vehicle Sensors", "Steering Diagnostics",
                  "Dynamic Coasting (Observation Only)", "AI Diagnostics (Offline)",
                  "Diagnostic Logs", "Advanced Diagnostics"),
}
SYSTEM_TESTING = ("System Health", "Built-in Sound Test")
# Only validated cosmetic/notification values. No device IDs, CarParams, torque
# tuning, engagement, experimental mode, camera/audio consent or updater keys.
# Registry is ACpilot-owned; nothing here is written into openpilot Params.
PREFERENCE_DEFAULTS = {
  "Compass": True,
  "RainbowMode": True,
  "ShowTurnSignals": True,
  "BlindSpot": True,
  "TorqueBar": True,
  "GreenLightAlert": True,
  "LeadDepartAlert": True,
  "IsMetric": False,
}


def import_preferences(settings):
  """Allowlist booleans only; unknown or malformed values are ignored."""
  return {key: settings[key] if type(settings.get(key)) is bool else default
          for key, default in PREFERENCE_DEFAULTS.items()}


class MigrationTests(unittest.TestCase):
  def setUp(self):
    self.parked = ParkEvidence(True, True, True, True, True)
    self.beta = Candidate(Channel.BETA, "a" * 40, True, True, True, True, True)
    self.stable = Candidate(Channel.STABLE, "b" * 40, True, True, True, True, True)
    self.initial = Selection()

  def test_each_interlock_fails_closed(self):
    for key in vars(self.parked):
      for value in (False, None, 1):
        evidence = replace(self.parked, **{key: value})
        self.assertEqual(request_channel(self.initial, self.beta, evidence, confirmed=True), self.initial)

  def test_each_validation_gate_fails_closed(self):
    for key in vars(self.beta):
      if key.endswith("verified"):
        self.assertEqual(request_channel(self.initial, replace(self.beta, **{key: False}),
                                         self.parked, confirmed=True), self.initial)
    self.assertFalse(replace(self.beta, commit="main").eligible)
    self.assertFalse(replace(self.beta, channel="arbitrary").eligible)

  def test_requires_confirmation(self):
    self.assertEqual(request_channel(self.initial, self.beta, self.parked), self.initial)

  def test_round_trip_requires_verified_boot(self):
    pending = request_channel(self.initial, self.beta, self.parked, confirmed=True)
    self.assertEqual(pending.active, Channel.STABLE)
    self.assertEqual(pending.pending, self.beta)
    self.assertEqual(acknowledge_boot(pending, self.beta, self.parked), pending)
    self.assertEqual(acknowledge_boot(pending, self.stable, self.parked, healthy=True), pending)
    self.assertEqual(acknowledge_boot(pending, self.beta, ParkEvidence(), healthy=True), pending)
    active = acknowledge_boot(pending, self.beta, self.parked, healthy=True)
    self.assertEqual(active, Selection(Channel.BETA))
    back = request_channel(active, self.stable, self.parked, confirmed=True)
    self.assertEqual(acknowledge_boot(back, self.stable, self.parked, healthy=True), self.initial)

  def test_pending_cannot_be_replaced(self):
    pending = request_channel(self.initial, self.beta, self.parked, confirmed=True)
    self.assertEqual(request_channel(pending, replace(self.beta, commit="c" * 40), self.parked,
                                     confirmed=True), pending)
    self.assertEqual(cancel_pending(pending), self.initial)
    self.assertEqual(request_channel(self.initial, self.stable, self.parked, confirmed=True), self.initial)

  def test_preference_allowlist(self):
    settings = import_preferences({"RainbowMode": False, "IsMetric": "true", "CarParamsPersistent": "private",
                                   "Mads": True, "RecordAudio": True, "ExperimentalMode": True})
    self.assertFalse(settings["RainbowMode"])
    self.assertFalse(settings["IsMetric"])
    self.assertEqual(set(settings), set(PREFERENCE_DEFAULTS))
    self.assertTrue(settings["Compass"])

  def test_menu_contract(self):
    self.assertEqual(tuple(MENUS), ("Driving", "Appearance", "System", "Diagnostics"))
    self.assertEqual(MENUS["Diagnostics"][0], "System Testing")
    self.assertEqual(SYSTEM_TESTING, ("System Health", "Built-in Sound Test"))


if __name__ == "__main__":
  unittest.main(verbosity=2)
