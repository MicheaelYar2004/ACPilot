# ACpilot | MDX engagement investigation

**Disposition — keep the rollback.** This development branch is for offline review. No device installation, merge, automatic recording, custom upload, new sensor subscriptions, control output or safety changes. The cause of the failures remains open.

## Evidence by revision

| Revision | What changed | What we know |
| --- | --- | --- |
| 548f96d | Before automatic observation | Reference for the manager process list and uploader |
| d713572 | On-road recorder and custom upload copy | Communication and scheduler warnings confirmed in historical logs |
| a00c6bb | Recorder startup removed | Intermediate change, no isolated performance result |
| bfcd2ec | Custom uploader path removed | Both files match 548f96d. Engagement reported restored. A clean 12-mile route spans about 21 min 39 s and has 22 qlogs. Route metadata confirms this revision. Its sample-level results remain unverified. |

Historical review covered 29 qlogs across four routes, of which 28 were readable, plus seven full segments of the later failure. Exclude the truncated segment. All 1,515 embedded observer rows reported missing_or_invalid_data. These were heartbeat or transition records. They cannot establish detection accuracy or count missed red lights. The historical recorder did not identify the rejecting input.

* Earlier failure — commIssue/noEntry. A later calibrated interval still carried invalid liveCalibration envelopes at 100%. The calibration percentage and message validity are independent. Other invalid topics included driverMonitoringState, longitudinalPlan, livePose, liveDelay, liveTorqueParameters and radarState.
* Later failure — selfdrivedLagging/noEntry. In the reviewed full segments carState ran around 86–92 Hz against a 100 Hz nominal rate. CAN envelopes were near 6,000 per minute and cameraOdometry near 1,200 per minute. Repeated SPI NACK messages (roughly 100–160/min) warrant comparison. They do not by themselves identify a failed component.
* The observer consumed roughly 6–8% of one core in sampled process data. The uploader was near zero in those samples. Averages cannot rule out short stalls. Removing both paths and restarting changed several variables together.

## Where to look next

1. In selfdrive/selfdrived/selfdrived.py, commIssue can follow failed liveness or validity checks. Frequency alone has a distinct event. selfdrivedLagging uses the ratekeeper. Preserve these checks. In selfdrive/selfdrived/events.py the communication detail lists at most four failing services. The display cannot identify the first upstream failure.
2. In selfdrive/locationd/calibrationd.py, publication validity depends on carState and cameraOdometry via SubMaster.all_checks(). The subscriber polls cameraOdometry at 20 Hz. cereal/messaging/__init__.py checks receive timing at the subscriber. An aggregate publisher rate of 86–92 Hz does not prove a 20 Hz subscriber failed. Compare maximum gaps, bad validity, receiver error lists and the first invalid calibration time.
3. selfdrive/car/card.py drains queued CAN packets per cycle. Multiple input packets can feed one carState publication. Inspect scheduling, CAN validity, panda faults, SPI retries, CPU load, thermal state, memory pressure, process exits and model drop rate around each event. An envelope count alone does not establish delivery deadlines.
4. selfdrive/controls/radard.py checks modelV2, carState and liveTracks. Invalid radarState blocks observer classification. That explains a rejection when present but does not establish which producer failed or why. Check the order of failures against full logs.
5. Start with the existing rollback route. Compare equal-duration warmed-up intervals separately from startup. If symptoms recur on bfcd2ec, the removed paths are not necessary to trigger them. If absent, the rollback has supporting evidence but the two changes remain confounded. Separate recorder CPU, disk I/O and upload-copy costs only in isolated bench replay with no vehicle connection. Retain the same input and build environment across trials. No live A/B tests.

## Sensor matrix

| Source | Offline use | Limitation |
| --- | --- | --- |
| carState | Speed, acceleration, pedals, cruise, brake hold, steering angle and torque, indicators | Cruise enabled alone does not identify control ownership |
| modelV2 velocity | Predicted stop candidate | No traffic light color or intersection classification |
| radarState.leadOne | Distance, relative speed, acceleration, association flag | A lead can come from vision. It does not establish direct factory radar access |
| carParams and liveTracks | Configuration and track count where fresh | Honda Bosch interface sets radarUnavailable. No confirmed MDX raw tracks. Missing stays unknown |
| WHEEL_SPEEDS | Four wheel speeds converted from km/h | Requires matching parameters, DBC, bus, valid fresh frames and full logs |
| RADAR_HUD | HUD lead flag and raw distance | Units unverified. No radar target identity |
| ACC_CONTROL | Brake request, lights and acceleration request | Commands observed in a recording do not measure actual brake pressure |
| stockAeb | Reported intervention flag | Cannot certify CMBS, FCW or emergency braking readiness |
| Blind spots | Only if enableBsm is set | Honda interface currently gates support to CR-V 5G. No MDX blind-spot finding |

No active radar interrogation, ECU changes, CAN injection, longitudinal takeover, cruise cancellation or steering changes. Retain stock ACC. The Bosch CAN-FD path excludes alpha longitudinal. Never infer safety-system health from silence.

## Offline diagnostics

Run locally with Node 24+ including native zlib Zstandard support. Pass explicit downloaded segment paths, one route per invocation. No network or dependency installation is required by the utility.

~~~sh
node tools/acpilot_status.mjs --test
node tools/acpilot_status.mjs /local/0/qlog.zst /local/1/qlog.zst
node tools/acpilot_status.mjs /local/0/rlog.zst
~~~

Each JSON line identifies the input by zero-based argument index. Compare samples, invalid counts, recordedHz and maxGapMs by service. Warning counts are display samples, not unique incidents. State samples describe selfdriveState only and do not establish steering activity or factory ACC behavior. Hash matches are hints from initData. Verify the route commit independently. No output contains raw message text, identifiers, video or coordinates.

This narrow parser assumes the Event schema on the two investigated builds. It requires carState and an end sentinel, rejects incomplete framing, and skips unsupported nested pointers for state fields. Check decoded denominators before interpreting zeros. Rates span the first to last recorded sample within each segment. Boundary gaps are excluded. qlogs decimate carState and selfdriveState by ten and generally omit modelV2 and liveTracks. Do not derive full-rate timing or coasting accuracy from qlogs. Use the native reader for definitive analysis.

In a matching ACpilot development environment, use local files only.

~~~sh
python -m tools.dynamic_coasting --self-test
python -m tools.dynamic_coasting --extract /local/historical/qlog.zst
python -m tools.dynamic_coasting --replay /local/0/rlog.zst
~~~

Extraction only applies to historical custom uploads. Replay starts fresh per file. Missing, invalid, future and stale inputs have distinct reasons. Invalid model or lead values suppress classification. Compare sustained candidates against independently labeled stops and lead behavior before reporting precision or recall. Never label a predicted stop as a confirmed red light.

## Interface and audio audit

* The Mici card renderer can fall back to native text for icons, multiline or translated strings, oversized words, or insufficient space. The native path lowercases text and has a secondary-size check for over 24 characters after an over-18 branch, making the smaller size unreachable. The photos are consistent with fallback. The precise rendering path remains unconfirmed. Reproduce both warnings at native resolution off-device, including long service names, translations and critical alerts. Preserve the original message and priority. No on-road renderer changes here.
* soundd maps engage, disengage, refuse, prompt, distracted, soft and immediate warnings separately. Green light and lead departure share a chime. Steering variants depend on event and severity. A preview does not verify driving playback. The volume base of one makes the calculated multiplier constant for finite inputs. Initial gain and emergency ramp still exist. No sound routing, gain or assets changed. Verify playback only in an isolated fixture.
* Settings already includes Status. The branch separates the driver camera model from monitoring and adds parked stream checks using existing subscriptions. Unknown offroad is expected for sleeping services. No status certifies vehicle readiness. Verify simulated invalid, stale, missing, ignition-on and fresh cases before any release.

## Verification and rollback

The analyzer core passed synthetic tests for sample rates, invalid data, state flags, calibrated-but-invalid messages and incomplete segments. Native Node decompression, Python tests, actual rollback segment decoding, display rendering and audio playback remain unverified. No road testing requested. Keep raw route files private.

Changes are confined to tools/acpilot_status.mjs, tools/dynamic_coasting.py, selfdrive/ui/sunnypilot/mici/layouts/acpilot_test.py and this report. Use the branch history for exact commits. To abandon this experiment, leave the device on bfcd2ec and use a separate clean checkout of that revision for comparisons. No device rollback is required. Do not merge until the data comparison, cause, independent review and explicit release decision are complete.
