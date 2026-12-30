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


# Exercise the actual native module without importing the device runtime.
import ast
import importlib.util
from pathlib import Path
import sys

CHANNEL_PATH = Path(__file__).resolve().parents[1] / "openpilot/selfdrive/ui/mici/layouts/settings/acpilot_channel.py"
spec = importlib.util.spec_from_file_location("acpilot_channel", CHANNEL_PATH)
channel = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = channel
spec.loader.exec_module(channel)


class ChannelTransactionTests(unittest.TestCase):
  def setUp(self):
    self.stable = channel.Release(channel.Channel.STABLE, "1" * 40, "a" * 64, True, True, True, True, True)
    self.beta = channel.Release(channel.Channel.BETA, "2" * 40, "b" * 64, True, True, True, True, True)
    self.registry = {r.channel: r for r in (self.stable, self.beta)}

  def prepare(self, parked=True, confirmed=True):
    return channel.prepare("master", self.stable.commit, channel.Channel.BETA, parked, confirmed, self.registry)

  def test_real_registry_empty_and_read_only(self):
    self.assertEqual(dict(channel.APPROVED_RELEASES), {})
    self.assertIsNone(channel.prepare("master", self.stable.commit, channel.Channel.BETA, True, True))
    self.assertEqual(channel.preview("master", self.stable.commit, channel.Channel.BETA, True), "Locked: release validation pending")
    with self.assertRaises(TypeError):
      channel.APPROVED_RELEASES[channel.Channel.BETA] = self.beta

  def test_park_and_confirmation_are_strict(self):
    for bad in (False, None, 1, "true"):
      self.assertIsNone(self.prepare(parked=bad))
      self.assertIsNone(self.prepare(confirmed=bad))
    self.assertIsNone(channel.prepare("dev", self.stable.commit, channel.Channel.BETA, True, True, self.registry))
    self.assertIsNone(channel.prepare("master", "1" * 7, channel.Channel.BETA, True, True, self.registry))
    self.assertIsNone(channel.prepare("master", "3" * 40, channel.Channel.BETA, True, True, self.registry))
    self.assertIsNone(channel.prepare("master", self.stable.commit, channel.Channel.STABLE, True, True, self.registry))

  def test_all_release_approvals_required_on_both_channels(self):
    for release in (self.stable, self.beta):
      for name in vars(release):
        if name.endswith("verified"):
          registry = self.registry | {release.channel: replace(release, **{name: False})}
          self.assertIsNone(channel.prepare("master", self.stable.commit, channel.Channel.BETA, True, True, registry), name)
    registry = self.registry | {channel.Channel.BETA: replace(self.beta, artifact_sha256="bad")}
    self.assertIsNone(channel.prepare("master", self.stable.commit, channel.Channel.BETA, True, True, registry))

  def test_staging_requires_exact_branch_commit_artifact_and_park(self):
    plan = self.prepare()
    for values in (("master", self.beta.commit, self.beta.artifact_sha256, True, True),
                   ("beta", "3" * 40, self.beta.artifact_sha256, True, True),
                   ("beta", self.beta.commit[:7], self.beta.artifact_sha256, True, True),
                   ("beta", self.beta.commit, "c" * 64, True, True),
                   ("beta", self.beta.commit, self.beta.artifact_sha256, False, True),
                   ("beta", self.beta.commit, self.beta.artifact_sha256, True, False)):
      rejected = channel.verify_staged(plan, *values)
      self.assertEqual(rejected.phase, "cancelled")
      self.assertIsNone(channel.verify_boot(rejected, "beta", self.beta.commit, True, True))

  def test_boot_health_and_exact_recovery(self):
    staged = channel.verify_staged(self.prepare(), "beta", self.beta.commit, self.beta.artifact_sha256, True, True)
    self.assertEqual(staged.phase, "staged")
    successful = channel.verify_boot(staged, "beta", self.beta.commit, True, True)
    self.assertEqual(successful.phase, "complete")
    for branch, commit, health, recovery in (("beta", self.beta.commit, False, True),
                                             ("beta", self.beta.commit, True, False),
                                             ("beta", "3" * 40, True, True)):
      failed = channel.verify_boot(staged, branch, commit, health, recovery)
      self.assertEqual(failed.phase, "recovery_required")
      self.assertEqual(channel.verify_recovery(failed, "master", "3" * 40, True), failed)
      self.assertEqual(channel.verify_recovery(failed, "master", self.stable.commit, False), failed)
      self.assertEqual(channel.verify_recovery(failed, "master", self.stable.commit, True).phase, "rolled_back")

  def test_reverse_switch_rehearsal(self):
    plan = channel.prepare("beta", self.beta.commit, channel.Channel.STABLE, True, True, self.registry)
    self.assertEqual(plan.source, self.beta)
    self.assertEqual(plan.target, self.stable)
    staged = channel.verify_staged(plan, "master", self.stable.commit, self.stable.artifact_sha256, True, True)
    self.assertEqual(channel.verify_boot(staged, "master", self.stable.commit, True, True).phase, "complete")

  def test_native_selector_has_no_updater_writes(self):
    settings = CHANNEL_PATH.parent / "settings.py"
    tree = ast.parse(settings.read_text())
    selector = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ChannelSelectionLayout")
    forbidden = {"put", "put_bool", "check_for_update", "_signal_updater", "reboot", "publish", "send"}
    self.assertFalse({n.attr for n in ast.walk(selector) if isinstance(n, ast.Attribute)} & forbidden)
    self.assertIn("SoftwareLayoutMici(allow_branch_selection=False)", settings.read_text())


  def test_acpilot_software_menu_omits_generic_install_controls(self):
    from types import SimpleNamespace as NS

    source = CHANNEL_PATH.parent / "software.py"
    tree = ast.parse(source.read_text())
    layout = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SoftwareLayoutMici")
    calls = []

    class Scroller:
      def __init__(self):
        self._scroller = NS(add_widgets=lambda widgets: setattr(self, "widgets", widgets))

    class Button:
      def __init__(self, *args, **kwargs):
        self.args = args
        self.enabled = True

      def set_enabled(self, enabled):
        self.enabled = enabled

    def tracked(name):
      def construct(*args):
        calls.append(name)
        return Button(name)
      return construct

    namespace = {"NavScroller": Scroller, "BigButton": Button, "SoftwareInfoLayoutMici": Button,
                 "EngagedConfirmationButton": Button, "gui_app": NS(texture=lambda *args: None),
                 **{name: tracked(name) for name in ("CheckUpdateButton", "InstallUpdateButton", "TargetBranchButton")}}
    exec(compile(ast.Module(body=[layout], type_ignores=[]), str(source), "exec"), namespace)
    software = namespace["SoftwareLayoutMici"]
    locked = software(allow_branch_selection=False)
    self.assertEqual(calls, [])
    self.assertEqual(locked.widgets[1].args, ("updates locked", "release validation pending"))
    self.assertFalse(locked.widgets[1].enabled)
    software()
    self.assertEqual(calls, ["CheckUpdateButton", "InstallUpdateButton", "TargetBranchButton"])


class ChannelGitBenchTests(unittest.TestCase):
  """Local repository fixture, not the ACPilot repository or a vehicle updater."""
  def test_moving_branch_rejected_and_pinned_release_recoverable(self):
    import hashlib
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(prefix="acpilot-channel-rehearsal-") as tmp:
      repo = Path(tmp)
      def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.STDOUT)
      def sha(ref):
        return git("rev-parse", ref).decode().strip()
      def artifact(ref):
        return hashlib.sha256(git("archive", "--format=tar", ref)).hexdigest()
      def revision(text):
        (repo / "version.txt").write_text(text)
        git("add", "version.txt")
        git("commit", "-m", text)
        return sha("HEAD")

      git("init", "--initial-branch=master")
      git("config", "user.name", "ACpilot software bench")
      git("config", "user.email", "bench@example.invalid")
      stable_sha = revision("stable fixture")
      git("branch", "rollback-fixture", stable_sha)
      git("checkout", "-b", "beta")
      beta_sha = revision("beta fixture")
      stable = channel.Release(channel.Channel.STABLE, stable_sha, artifact(stable_sha), True, True, True, True, True)
      beta = channel.Release(channel.Channel.BETA, beta_sha, artifact(beta_sha), True, True, True, True, True)
      registry = {r.channel: r for r in (stable, beta)}
      plan = channel.prepare("master", stable_sha, channel.Channel.BETA, True, True, registry)
      self.assertIsNotNone(plan)
      moved_sha = revision("unapproved later beta fixture")
      self.assertNotEqual(sha("beta"), beta_sha)
      self.assertEqual(channel.verify_staged(plan, "beta", moved_sha, artifact(moved_sha), True, True).phase, "cancelled")
      staged = channel.verify_staged(plan, "beta", beta_sha, artifact(beta_sha), True, True)
      self.assertEqual(staged.phase, "staged")
      failed = channel.verify_boot(staged, "beta", beta_sha, False, True)
      self.assertEqual(failed.phase, "recovery_required")
      self.assertEqual(sha("rollback-fixture"), stable_sha)
      self.assertEqual(artifact("rollback-fixture"), stable.artifact_sha256)
      self.assertEqual(channel.verify_recovery(failed, "master", sha("rollback-fixture"), True).phase, "rolled_back")


class ChannelFilesystemBenchTests(unittest.TestCase):
  """Synthetic byte fixtures only; no device paths, archives, mounts, or installation.

  A simulated abrupt stop between operations is not a physical power-loss test.
  This exercises the exact-release contract with real file reads and renames.
  """
  def test_interrupted_switches_preserve_verified_source(self):
    import hashlib
    import json
    import os
    import tempfile

    def digest(data):
      return hashlib.sha256(data).hexdigest()

    def atomic_fixture_write(path, data):
      partial = path.with_suffix(".partial")
      with partial.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
      os.replace(partial, path)
      # Sync the directory entry on the Linux hosted bench.
      if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
          os.fsync(fd)
        finally:
          os.close(fd)

    stable_bytes = b"synthetic Stable image v1"
    beta_bytes = b"synthetic Beta image v2"
    stable = channel.Release(channel.Channel.STABLE, "1" * 40, digest(stable_bytes), True, True, True, True, True)
    beta = channel.Release(channel.Channel.BETA, "2" * 40, digest(beta_bytes), True, True, True, True, True)
    registry = {r.channel: r for r in (stable, beta)}

    for stop in ("download incomplete", "candidate staged", "rollback saved", "journal saved", "replacement before healthy boot"):
      with self.subTest(stop=stop), tempfile.TemporaryDirectory(prefix="acpilot-fixture-") as tmp:
        root = Path(tmp)
        active, backup, candidate, journal = (root / name for name in ("active.bin", "backup.bin", "candidate.bin", "transaction.json"))
        atomic_fixture_write(active, stable_bytes)
        plan = channel.prepare("master", stable.commit, channel.Channel.BETA, True, True, registry)
        self.assertIsNotNone(plan)
        if stop == "download incomplete":
          atomic_fixture_write(candidate, beta_bytes[:5])
          rejected = channel.verify_staged(plan, "beta", beta.commit, digest(candidate.read_bytes()), True, True)
          self.assertEqual(rejected.phase, "cancelled")
        else:
          atomic_fixture_write(candidate, beta_bytes)
          staged = channel.verify_staged(plan, "beta", beta.commit, digest(candidate.read_bytes()), True, True)
          self.assertEqual(staged.phase, "staged")
          if stop != "candidate staged":
            atomic_fixture_write(backup, active.read_bytes())
            self.assertEqual(digest(backup.read_bytes()), stable.artifact_sha256)
            if stop != "rollback saved":
              evidence = {"source": stable.commit, "source_hash": stable.artifact_sha256,
                          "target": beta.commit, "target_hash": beta.artifact_sha256}
              atomic_fixture_write(journal, json.dumps(evidence).encode())
              if stop == "replacement before healthy boot":
                atomic_fixture_write(active, candidate.read_bytes())
                self.assertEqual(digest(active.read_bytes()), beta.artifact_sha256)

        # Simulate restart at the chosen checkpoint, with no healthy boot attestation.
        if digest(active.read_bytes()) != stable.artifact_sha256:
          self.assertTrue(journal.is_file())
          restored = json.loads(journal.read_text())
          self.assertEqual(restored, {"source": stable.commit, "source_hash": stable.artifact_sha256,
                                      "target": beta.commit, "target_hash": beta.artifact_sha256})
          self.assertEqual(digest(backup.read_bytes()), restored["source_hash"])
          failed = channel.verify_boot(staged, "beta", beta.commit, False, True)
          self.assertEqual(failed.phase, "recovery_required")
          atomic_fixture_write(active, backup.read_bytes())
          self.assertEqual(channel.verify_recovery(failed, "master", stable.commit, True).phase, "rolled_back")
        self.assertEqual(active.read_bytes(), stable_bytes)
        self.assertEqual(digest(active.read_bytes()), stable.artifact_sha256)

  def test_corrupted_rollback_has_no_success_attestation(self):
    import hashlib
    import tempfile

    with tempfile.TemporaryDirectory(prefix="acpilot-fixture-") as tmp:
      backup = Path(tmp) / "backup.bin"
      original = b"synthetic Stable image"
      backup.write_bytes(original)
      stable_hash = hashlib.sha256(original).hexdigest()
      stable = channel.Release(channel.Channel.STABLE, "1" * 40, stable_hash, True, True, True, True, True)
      beta = channel.Release(channel.Channel.BETA, "2" * 40, "b" * 64, True, True, True, True, True)
      plan = channel.prepare("master", stable.commit, channel.Channel.BETA, True, True,
                             {r.channel: r for r in (stable, beta)})
      staged = channel.verify_staged(plan, "beta", beta.commit, beta.artifact_sha256, True, True)
      backup.write_bytes(b"corrupted snapshot")
      integrity = hashlib.sha256(backup.read_bytes()).hexdigest() == stable_hash
      self.assertFalse(integrity)
      failed = channel.verify_boot(staged, "beta", beta.commit, False, integrity)
      self.assertEqual(failed.phase, "recovery_required")
      self.assertEqual(channel.verify_recovery(failed, "master", stable.commit, integrity), failed)


if __name__ == "__main__":
  unittest.main(verbosity=2)
