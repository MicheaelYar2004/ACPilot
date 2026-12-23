# ACpilot audio review — not a driving-alert replacement

These files are audition candidates approved for review by the fork owner, not validated
vehicle warnings. The existing runtime sound list, alert escalation, quiet mode, and
vehicle-control paths are deliberately unchanged. Do not substitute the review assets
for live warnings before appropriate engineering and human-factors validation.

- Engage and disengage have matching Mici/Tizi files.
- #3 and #5 share the proposed refused tone.
- #6 and #8 share two whoops followed by one second of silence; voice work is deferred.
- #9 is a bounded preview of continuously repeating Master Caution chimes.
- #10 is two whoops followed by the same rapid chimes.
- #7, #12, #13, #14, and #15 reuse the selected original assets.
- #11 is omitted; existing factory and software blind-spot warnings are untouched.

The draft Mici Settings > Test screen offers Status (read-only telemetry availability
and reported faults) and Alerts (single bounded file auditions). Audio audition is
only permitted with fresh device/manager/panda information confirming ignition off,
no controls allowed, and the stock sound daemon idle. A state change or leaving the
page cancels an audition. Real alerts are never simulated or modified.

The third-party source recordings were supplied by the owner for review; verify
usage and redistribution rights before publishing these as release assets.
The draft has not been validated on a Comma device. Test it in a bench setup
before considering any release. Tizi audio aliases are included; native Test
navigation is initially implemented only for Mici.
