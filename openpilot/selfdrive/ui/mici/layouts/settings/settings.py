import time

from openpilot.common.params import Params
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.layouts.settings.acpilot_diagnostics import PAGES, snapshot, parked_evidence
from openpilot.selfdrive.ui.mici.layouts.settings.acpilot_channel import Channel, channel_for, full_sha, preview
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl
from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.software import SoftwareLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.firehose import FirehoseLayout
from openpilot.system.ui.lib.application import gui_app, FontWeight


class SettingsBigButton(BigButton):
  def _get_label_font_size(self):
    return 64 if len(self.text) <= 7 else 48


def _section(*widgets):
  panel = NavScroller()
  panel._scroller.add_widgets(list(widgets))
  return panel


def _entry(text, panel, icon=None, *, top_level=False):
  button_type = SettingsBigButton if top_level else BigButton
  button = button_type(text, "", icon)
  button.set_click_callback(lambda: gui_app.push_widget(panel))
  return button


def _pending(text, status="not available yet"):
  # Beta source scaffold: no feature or safety-control changes are performed.
  button = BigButton(text, status)
  button.set_enabled(False)
  return button


class DiagnosticsLayout(NavScroller):
  """Native diagnostic cards refresh local telemetry; never send commands."""
  def __init__(self, page):
    super().__init__()
    self._last_refresh = -1.0
    self._cards = []
    for title, key in PAGES[page]:
      card = BigButton(title, "Unknown")
      card.set_enabled(False)
      self._cards.append((key, card))
    self._scroller.add_widgets([card for _, card in self._cards])

  def _update_state(self):
    super()._update_state()
    now = time.monotonic()
    if self._last_refresh >= 0 and now - self._last_refresh < 0.5:
      return
    self._last_refresh = now
    values = snapshot(ui_state.sm, now, ui_state.acpilot_observer)
    for key, card in self._cards:
      value = values.get(key, "Unknown")
      if value != card.get_value():
        card.set_value(value)


class ChannelSelectionLayout(NavScroller):
  """Preview fixed channels from running revision and current park evidence."""
  def __init__(self):
    super().__init__()
    self._target = None
    self._current = _pending("current channel", "Unknown")
    self._plan = _pending("switch preview", "Select Stable or Beta")
    stable = BigButton("preview Stable", "master")
    beta = BigButton("preview Beta", "beta")
    cancel = BigButton("clear preview", "")
    stable.set_click_callback(lambda: self._select(Channel.STABLE))
    beta.set_click_callback(lambda: self._select(Channel.BETA))
    cancel.set_click_callback(lambda: self._select(None))
    self._scroller.add_widgets([self._current, stable, beta, self._plan, cancel,
                               _entry("parked evidence", DiagnosticsLayout("channel"))])

  def _select(self, target):
    self._target = target
    self._refresh()

  def _refresh(self):
    branch = ui_state.params.get("GitBranch")
    commit = ui_state.params.get("GitCommit")
    active = channel_for(branch)
    label = active.label if active is not None else "Unknown"
    self._current.set_value(f"{label} ({commit[:7]})" if full_sha(commit) else label)
    if self._target is None:
      self._plan.set_value("Select Stable or Beta")
    else:
      parked = parked_evidence(ui_state.sm, time.monotonic()) == "Park evidence observed; still locked"
      self._plan.set_value(f"{self._target.label}: {preview(branch, commit, self._target, parked)}")

  def _update_state(self):
    super()._update_state()
    self._refresh()


class SettingsLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._params = Params()

    # Preserve upstream driving controls and driver monitoring without changes.
    driving_panel = _section(
      _entry("driving controls", DrivingLayoutMici()),
      _pending("green light alert", "no validated signal source"),
      _pending("lead departure alert", "offline research only"),
      _entry("factory ACC status", DiagnosticsLayout("acc")),
    )
    driving_btn = _entry("driving", driving_panel, gui_app.texture("icons_mici/wheel.png", 64, 64), top_level=True)

    self._device_panel = DeviceLayoutMici()
    appearance_panel = _section(
      BigParamControl("compass", "Compass", description="Show GPS course only when a reliable fix is available."),
      BigParamControl("rainbow path", "RainbowMode", description="Color the engaged factory-ACC path. Standard warning colors are unchanged."),
      BigParamControl("turn signals", "ShowTurnSignals", description="Supplemental indicators for reported vehicle turn signals."),
      BigParamControl("blind spot indicators", "BlindSpot", description="Show reported positive blind spot warnings. Never use this display to determine that a lane is clear."),
      BigParamControl("torque bar", "TorqueBar", description="Show the upstream steering utilization display. Critical alerts take priority."),
      _entry("units", self._device_panel),
    )
    appearance_btn = _entry("appearance", appearance_panel, top_level=True)

    # No update-channel writes or reboot callbacks until both device channels
    # and recovery are validated. Existing upstream updater is unchanged.
    system_panel = _section(
      _entry("stable / beta", ChannelSelectionLayout()),
      _entry("device", self._device_panel, gui_app.texture("icons_mici/settings/device_icon.png", 72, 58)),
      _entry("network", NetworkLayoutMici(), gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 76, 56)),
      _entry("ACpilot software", SoftwareLayoutMici(allow_branch_selection=False), gui_app.texture("icons_mici/settings/software.png", 64, 75)),
      _entry("firehose", FirehoseLayout(), gui_app.texture("icons_mici/settings/firehose.png", 52, 62)),
    )
    # Keep the top-level pairing-scroll anchor and original pairing workflow.
    self._device_button = _entry("system", system_panel, gui_app.texture("icons_mici/settings/device_icon.png", 72, 58), top_level=True)

    testing_panel = _section(
      _entry("system health", DiagnosticsLayout("system")),
      _pending("built-in sound test", "audio port pending"),
    )
    diagnostics_panel = _section(
      _entry("system testing", testing_panel),
      _entry("vehicle sensors", DiagnosticsLayout("vehicle")),
      _entry("steering diagnostics", DiagnosticsLayout("steering")),
      _entry("dynamic coasting", DiagnosticsLayout("coasting")),
      _entry("AI diagnostics", DiagnosticsLayout("ai")),
      _entry("diagnostic logs", DiagnosticsLayout("logs")),
      _entry("advanced diagnostics", DeveloperLayoutMici(), gui_app.texture("icons_mici/settings/developer_icon.png", 64, 60)),
    )
    diagnostics_btn = _entry("diagnostics", diagnostics_panel, top_level=True)

    self._scroller.add_widgets([
      driving_btn,
      appearance_btn,
      self._device_button,
      diagnostics_btn,
    ])

    self._font_medium = gui_app.font(FontWeight.MEDIUM)

  def show_pairing(self):
    gui_app.push_widget(self)
    # add settings in the back stack without showing its entrance animation.
    self._y_pos_filter.x = 0.0
    self.set_visible(lambda: self.enabled or self._device_panel.is_dismissing)
    self.set_shown_callback(self._scroll_to_device)
    gui_app.push_widget(self._device_panel)
    self._device_panel.set_shown_callback(self._on_pairing_shown)

  def _scroll_to_device(self):
    self._scroller._layout()
    offset = (self._device_button.rect.x + self._device_button.rect.width / 2) - (self._rect.x + self._rect.width / 2)
    self._scroller.scroll_to(offset, smooth=False)

  def _on_pairing_shown(self):
    self.set_visible(True)
    self._device_panel.scroll_to_pairing()
