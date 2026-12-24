# SlowSteer compatibility checkpoint — 2026-12-24

**Offline review only. Not a vehicle installation, integrated build, or safety approval.**

- ACpilot release-mici: `74361129ea8d423d2017abcec36aadb8f2cf9aa2` (verified unchanged).
- MVL openpilot slowsteer3: `4edbdf1d1134bc7db8eaf4878d30485d64c183c4` (verified unchanged).
- MVL opendbc candidate: `79e411a7b6489b357b26657fe1ffd44d3d4097b6`.

## Executed static contract check

Retrieved the CarParams schema, parameter producer and vehicle-model consumer at the pinned revisions. Parsed Python ASTs and compared three inertia/tire-stiffness field contracts, documented physical units and producer/consumer references. No vehicle code executed.

| Producer | Consumer | Result |
| --- | --- | --- |
| ACpilot | ACpilot | PASS — three contracts agree |
| MVL | MVL | PASS — three contracts agree |
| ACpilot | MVL | BLOCKED — three semantic mismatches |
| MVL | ACpilot | BLOCKED — three semantic mismatches |

Both mixed combinations are deliberately rejected. This is a static interface check only, not proof of runtime compatibility, handling or safety. Binary readability does not establish physical-unit equivalence.

## Outstanding validation

- Independent evidence for stock ACC, ABS, traction control, CMBS/AEB/FCW and stability-control steering interaction on the integrated artifact.
- Driver override, brake and cancel behavior, actuator limits, driver monitoring.
- Full integrated regression suite, software-in-the-loop and disconnected hardware-in-the-loop evidence.
- Qualified vehicle validation, not public-road or informal empty-lot testing.

Earlier standalone safety and controller passes do not cover a combined ACpilot build. MVL's reported 2022 MDX experience is not independent verification for this 2023 MDX.

**Disposition: integration blocked.** No driving-control source, firmware, production branch, alert routing, MADS or coasting changed. No installable artifact produced.

Reference: https://docs.comma.ai/concepts/safety/
