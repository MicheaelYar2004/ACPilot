"""ACpilot Stable/Beta release-selection and commit-pinned transaction model.

The UI may preview a channel request. No updater, shell, reboot, Params writes,
or installation bridge is present. APPROVED_RELEASES is deliberately empty
until independent build, hardware, safety and recovery sign-off is recorded.
A pinned commit is necessary but not sufficient to authorize a release.
"""
from dataclasses import dataclass, replace
from enum import Enum
import re
from types import MappingProxyType


class Channel(Enum):
  STABLE = "master"
  BETA = "beta"

  @property
  def label(self):
    return "Stable" if self is Channel.STABLE else "Beta"


def channel_for(branch):
  try:
    return Channel(branch)
  except (ValueError, TypeError):
    return None


def full_sha(value):
  return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def digest(value):
  return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class Release:
  channel: Channel
  commit: str
  artifact_sha256: str
  build_verified: bool = False
  hardware_verified: bool = False
  safety_verified: bool = False
  recovery_verified: bool = False
  signature_verified: bool = False

  @property
  def eligible(self):
    return (isinstance(self.channel, Channel) and full_sha(self.commit) and digest(self.artifact_sha256)
            and all(v is True for v in (self.build_verified, self.hardware_verified,
                                       self.safety_verified, self.recovery_verified, self.signature_verified)))


# No release is approved for an actual device switch. Never use moving branch
# heads or the rollback source backup as a substitute for hardware sign-off.
APPROVED_RELEASES = MappingProxyType({})


@dataclass(frozen=True)
class SwitchPlan:
  source: Release
  target: Release
  phase: str = "prepared"


def approved(registry, channel):
  release = registry.get(channel)
  return release if isinstance(release, Release) and release.channel is channel and release.eligible else None


def preview(branch, commit, target, parked, registry=APPROVED_RELEASES):
  current = channel_for(branch)
  if current is None or not full_sha(commit) or not isinstance(target, Channel):
    return "Locked: unknown running revision"
  if current is target:
    return "Already on this channel"
  if parked is not True:
    return "Locked: park evidence unavailable"
  source, candidate = approved(registry, current), approved(registry, target)
  if source is None or candidate is None or source.commit != commit:
    return "Locked: release validation pending"
  return "Ready for isolated switch rehearsal"


def prepare(branch, commit, target, parked, confirmed, registry=APPROVED_RELEASES):
  if confirmed is not True or preview(branch, commit, target, parked, registry) != "Ready for isolated switch rehearsal":
    return None
  return SwitchPlan(approved(registry, channel_for(branch)), approved(registry, target))


def verify_staged(plan, branch, commit, artifact_sha256, parked, integrity_verified):
  """Accept exact staged bytes only, never a floating ref or truncated SHA."""
  if not isinstance(plan, SwitchPlan) or plan.phase != "prepared":
    return None
  if (parked is not True or integrity_verified is not True or branch != plan.target.channel.value
      or commit != plan.target.commit or artifact_sha256 != plan.target.artifact_sha256):
    return replace(plan, phase="cancelled")
  return replace(plan, phase="staged")


def verify_boot(plan, branch, commit, health_verified, recovery_available):
  """Record a simulated result; never restarts a device or restores files."""
  if not isinstance(plan, SwitchPlan) or plan.phase != "staged":
    return None
  if (branch != plan.target.channel.value or commit != plan.target.commit
      or health_verified is not True or recovery_available is not True):
    return replace(plan, phase="recovery_required")
  return replace(plan, phase="complete")


def verify_recovery(plan, branch, commit, health_verified):
  if not isinstance(plan, SwitchPlan) or plan.phase != "recovery_required":
    return None
  if branch == plan.source.channel.value and commit == plan.source.commit and health_verified is True:
    return replace(plan, phase="rolled_back")
  return plan
