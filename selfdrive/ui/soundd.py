import math
import numpy as np
import time
import wave


from cereal import car, messaging, custom
from openpilot.common.basedir import BASEDIR
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import Ratekeeper
from openpilot.common.utils import retry
from openpilot.common.swaglog import cloudlog

from openpilot.system import micd
from openpilot.system.hardware import HARDWARE

from openpilot.sunnypilot.selfdrive.ui.quiet_mode import QuietMode

SAMPLE_RATE = 48000
SAMPLE_BUFFER = 4096 # (approx 100ms)
MAX_VOLUME = 1.0
MIN_VOLUME = 0.1
ALERT_RAMP_TIME = 4 # seconds to ramp to max volume for warningImmediate
SELFDRIVE_STATE_TIMEOUT = 5 # 5 seconds
FILTER_DT = 1. / (micd.SAMPLE_RATE / micd.FFT_SAMPLES)

AMBIENT_DB = 24 # DB where MIN_VOLUME is applied
DB_SCALE = 30 # AMBIENT_DB + DB_SCALE is where MAX_VOLUME is applied

VOLUME_BASE = 1
if HARDWARE.get_device_type() == "tizi":
  AMBIENT_DB = 30
  VOLUME_BASE = 1

AudibleAlert = car.CarControl.HUDControl.AudibleAlert
AudibleAlertSP = custom.SelfdriveStateSP.AudibleAlert

# Host review candidate: private, local sound slot, never serialized to
# cereal; negative value cannot collide with a Cap'n Proto enum ordinal.
_ACPILOT_ADVISORY_SLOT = -1
_ACPILOT_ADVISORY_TYPE = "e2eChime/permanent"

# Offline-review candidate: the original winning event + audible class must
# both match. Private slots are local to soundd, never serialized to cereal.
_ACPILOT_EVENT_SOUNDS = {
  "ldw/permanent": (-2, AudibleAlert.prompt, "lane_departure.wav"),
  "steerTempUnavailableSilent/warning": (-3, AudibleAlert.prompt, "steering_unavailable.wav"),
  "steerSaturated/warning": (-4, AudibleAlert.promptRepeat, "steering_limit.wav"),
}
_ACPILOT_SLOT_BASE = {slot: base for slot, base, _ in _ACPILOT_EVENT_SOUNDS.values()}



sound_list_sp: dict[int, tuple[str, int | None, float]] = {
  # AudibleAlertSP, file name, play count (none for infinite)
  AudibleAlertSP.promptSingleLow: ("prompt_single_low.wav", 1, MAX_VOLUME),
  AudibleAlertSP.promptSingleHigh: ("prompt_single_high.wav", 1, MAX_VOLUME),
}

sound_list: dict[int, tuple[str, int | None, float]] = {
  # AudibleAlert, file name, play count (none for infinite)
  AudibleAlert.engage: ("engage.wav", 1, MAX_VOLUME),
  AudibleAlert.disengage: ("disengage.wav", 1, MAX_VOLUME),
  AudibleAlert.refuse: ("refuse.wav", 1, MAX_VOLUME),

  AudibleAlert.prompt: ("prompt.wav", 1, MAX_VOLUME),
  AudibleAlert.promptRepeat: ("prompt.wav", None, MAX_VOLUME),
  AudibleAlert.promptDistracted: ("prompt_distracted.wav", None, MAX_VOLUME),

  AudibleAlert.warningSoft: ("warning_soft.wav", None, MAX_VOLUME),
  AudibleAlert.warningImmediate: ("warning_immediate.wav", None, MAX_VOLUME),

  **sound_list_sp,
  _ACPILOT_ADVISORY_SLOT: ("green_light.wav", 1, MAX_VOLUME),
}
# Inherit the original sample count and volume, including the repeat policy.
for _slot, _base, _file in _ACPILOT_EVENT_SOUNDS.values():
  sound_list[_slot] = (_file, *sound_list[_base][1:])

if HARDWARE.get_device_type() == "tizi":
  sound_list.update({
    AudibleAlert.engage: ("engage_tizi.wav", 1, MAX_VOLUME),
    AudibleAlert.disengage: ("disengage_tizi.wav", 1, MAX_VOLUME),
  })

def check_selfdrive_timeout_alert(sm):
  ss_missing = time.monotonic() - sm.recv_time['selfdriveState']

  if ss_missing > SELFDRIVE_STATE_TIMEOUT:
    if (sm['selfdriveState'].enabled or sm['selfdriveStateSP'].mads.enabled) and (ss_missing - SELFDRIVE_STATE_TIMEOUT) < 10:
      return True

  return False


class Soundd(QuietMode):
  def __init__(self):
    super().__init__()

    self.load_sounds()

    self.current_alert = AudibleAlert.none
    self.current_volume = MIN_VOLUME
    self.current_sound_frame = 0

    self.ramp_start_volume = MIN_VOLUME
    self.ramp_start_time = 0.

    self.selfdrive_timeout_alert = False

    self.spl_filter_weighted = FirstOrderFilter(0, 2.5, FILTER_DT, initialized=False)

  def load_sounds(self):
    self.loaded_sounds: dict[int, np.ndarray] = {}

    # Load all existing sounds exactly as before; the optional advisory
    # sound is loaded separately so a missing file cannot stop stock audio.
    for sound in sound_list:
      if sound == _ACPILOT_ADVISORY_SLOT or sound in _ACPILOT_SLOT_BASE:
        continue
      filename, play_count, volume = sound_list[sound]

      with wave.open(BASEDIR + "/selfdrive/assets/sounds/" + filename, 'r') as wavefile:
        assert wavefile.getnchannels() == 1
        assert wavefile.getsampwidth() == 2
        assert wavefile.getframerate() == SAMPLE_RATE

        length = wavefile.getnframes()
        self.loaded_sounds[sound] = np.frombuffer(wavefile.readframes(length), dtype=np.int16).astype(np.float32) / (2**16/2)

    self._load_optional_advisory()
    for slot in _ACPILOT_SLOT_BASE:
      self._load_optional_event_sound(slot)

  def _load_optional_event_sound(self, slot):
    # Missing, malformed or silent assets retain the original sample.
    try:
      with wave.open(BASEDIR + "/selfdrive/assets/sounds/" + sound_list[slot][0], 'r') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
          return
        count = wav.getnframes()
        if not 0 < count <= 5 * SAMPLE_RATE:
          return
        raw = wav.readframes(count)
        if len(raw) != count * 2:
          return
      samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / (2**16/2)
      if np.any(samples):
        self.loaded_sounds[slot] = samples
    except (OSError, EOFError, ValueError, wave.Error):
      return

  def _load_optional_advisory(self):
    # Advisory only. A bad/missing file keeps the existing shared prompt.
    filename = sound_list[_ACPILOT_ADVISORY_SLOT][0]
    try:
      with wave.open(BASEDIR + "/selfdrive/assets/sounds/" + filename, 'r') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
          return
        count = wav.getnframes()
        if not 0 < count <= 5 * SAMPLE_RATE:
          return
        raw = wav.readframes(count)
        if len(raw) != count * 2:
          return
      samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / (2**16/2)
      if not np.any(samples):
        return
      self.loaded_sounds[_ACPILOT_ADVISORY_SLOT] = samples
    except (OSError, EOFError, ValueError, wave.Error):
      return

  def get_sound_data(self, frames): # get "frames" worth of data from the current alert sound, looping when required

    ret = np.zeros(frames, dtype=np.float32)

    # Quiet Mode still sees the original audible class, not a private slot.
    if self.should_play_sound(_ACPILOT_SLOT_BASE.get(self.current_alert, self.current_alert)):
      num_loops = sound_list[self.current_alert][1]
      sound_data = self.loaded_sounds[self.current_alert]
      written_frames = 0

      while written_frames < frames:
        # Recompute both cursor and completed plays for EACH copied segment.
        # A PortAudio buffer can cross the end of a sample, including
        # multiple times for a short sample. Do not replay its tail.
        current_sound_frame = self.current_sound_frame % len(sound_data)
        loops = self.current_sound_frame // len(sound_data)
        if num_loops is not None and loops >= num_loops:
          break  # Keep the unwritten remainder of the buffer silent.
        available_frames = sound_data.shape[0] - current_sound_frame
        frames_to_write = min(available_frames, frames - written_frames)
        ret[written_frames:written_frames+frames_to_write] = sound_data[current_sound_frame:current_sound_frame+frames_to_write]
        written_frames += frames_to_write
        self.current_sound_frame += frames_to_write

    return ret * self.current_volume

  def callback(self, data_out: np.ndarray, frames: int, time, status) -> None:
    if status:
      cloudlog.warning(f"soundd stream over/underflow: {status}")
    data_out[:frames, 0] = self.get_sound_data(frames)

  def update_alert(self, new_alert):
    # A correctly bounded one-shot stops exactly at the end of its file.
    # Preserve the stock first-cycle clear hold; a longer custom sample
    # must not extend that hold beyond the original shared sample.
    current_alert_played_once = self.current_alert == AudibleAlert.none
    if not current_alert_played_once:
      hold = len(self.loaded_sounds[self.current_alert])
      if self.current_alert in _ACPILOT_SLOT_BASE:
        base = _ACPILOT_SLOT_BASE[self.current_alert]
        hold = min(hold, len(self.loaded_sounds[base]))
        # A muted custom notice must not be replayed after it has cleared.
        if not self.should_play_sound(base):
          hold = 0
      current_alert_played_once = self.current_sound_frame >= hold
    if self.current_alert != new_alert and (new_alert != AudibleAlert.none or current_alert_played_once):
      if new_alert == AudibleAlert.warningImmediate:
        self.ramp_start_volume = self.current_volume
        self.ramp_start_time = time.monotonic()
      self.current_alert = new_alert
      self.current_sound_frame = 0

  def get_audible_alert(self, sm):
    if sm.updated['selfdriveState']:
      state = sm['selfdriveState']
      new_alert = state.alertSound.raw
      # Use the stock prompt unless the winning event is the exact known
      # advisory and its optional sample loaded successfully. Do not replace
      # an already-playing stock prompt with an advisory on a same-ID
      # transition. Returning from advisory to stock prompt uses stock audio.
      if (new_alert == AudibleAlert.prompt and sm.valid['selfdriveState'] and
          state.alertType == _ACPILOT_ADVISORY_TYPE and
          _ACPILOT_ADVISORY_SLOT in self.loaded_sounds and
          self.current_alert != AudibleAlert.prompt):
        new_alert = _ACPILOT_ADVISORY_SLOT
      if sm.valid['selfdriveState']:
        route = _ACPILOT_EVENT_SOUNDS.get(state.alertType)
        if route is not None:
          slot, base, _ = route
          if new_alert == base and slot in self.loaded_sounds:
            new_alert = slot
      self.update_alert(new_alert)
    elif check_selfdrive_timeout_alert(sm):
      self.update_alert(AudibleAlert.warningImmediate)
      self.selfdrive_timeout_alert = True
    elif self.selfdrive_timeout_alert:
      self.update_alert(AudibleAlert.none)
      self.selfdrive_timeout_alert = False

  def calculate_volume(self, weighted_db):
    volume = ((weighted_db - AMBIENT_DB) / DB_SCALE) * (MAX_VOLUME - MIN_VOLUME) + MIN_VOLUME
    return math.pow(VOLUME_BASE, (np.clip(volume, MIN_VOLUME, MAX_VOLUME) - 1))

  @retry(attempts=10, delay=3)
  def get_stream(self, sd):
    # reload sounddevice to reinitialize portaudio
    sd._terminate()
    sd._initialize()
    return sd.OutputStream(channels=1, samplerate=SAMPLE_RATE, callback=self.callback, blocksize=SAMPLE_BUFFER)

  def soundd_thread(self):
    # sounddevice must be imported after forking processes
    import sounddevice as sd

    sm = messaging.SubMaster(['selfdriveState', 'selfdriveStateSP', 'soundPressure'])

    with self.get_stream(sd) as stream:
      rk = Ratekeeper(20)

      cloudlog.info(f"soundd stream started: {stream.samplerate=} {stream.channels=} {stream.dtype=} {stream.device=}, {stream.blocksize=}")
      while True:
        sm.update(0)

        self.load_param()

        # Always update volume, even when alert is playing
        if sm.updated['soundPressure']:
          self.spl_filter_weighted.update(sm["soundPressure"].soundPressureWeightedDb)
          self.current_volume = self.calculate_volume(float(self.spl_filter_weighted.x))

        self.get_audible_alert(sm)

        # Ramp up immediate warning sound over 4s
        if self.current_alert == AudibleAlert.warningImmediate:
          elapsed = time.monotonic() - self.ramp_start_time
          ramp_vol = float(np.interp(elapsed, [0, ALERT_RAMP_TIME], [self.ramp_start_volume, MAX_VOLUME]))
          self.current_volume = max(self.current_volume, ramp_vol)

        rk.keep_time()

        assert stream.active


def main():
  s = Soundd()
  s.soundd_thread()


if __name__ == "__main__":
  main()
