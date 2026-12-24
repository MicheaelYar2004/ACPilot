# ACpilot customization migration readiness — 2026-12-24

Offline planning and interface review only. No installable SlowSteer artifact and no vehicle-control change.

## Pinned checkpoint

- Production release-mici: 74361129ea8d423d2017abcec36aadb8f2cf9aa2.
- backup: verified identical to release-mici.
- MVL candidate: 4edbdf1d1134bc7db8eaf4878d30485d64c183c4.
- Production remains release-mici; do not assume a change of the underlying software base preserves settings or supports an in-place update.

## Source inventory

Compared the existing release to SunnyPilot 2026.002.004 (802cfde316258e978fd5de3c954e7b82574a2bf2). There are 31 custom files: 16 Python, 12 WAV, 2 PNG, and 1 Markdown. The baseline and candidate are different source layouts. A read-only AST comparison of nine changed Python files found seven candidate counterparts, all different from the old stock versions; two paths were absent at the expected locations. Missing paths are not proof of missing functionality.

| Module | Removed methods | Changed method signatures | Added methods |
| --- | ---: | ---: | ---: |
| Home | 0 | 2 | 3 |
| Main layout | 2 | 0 | 0 |
| Settings layout | 0 | 0 | 3 |
| Alert renderer | 1 | 0 | 1 |
| Augmented road view | 0 | 2 | 3 |
| Sound daemon | 0 | 0 | 0 |
| SunnyPilot settings | 0 | 0 | 2 |

Device and toggle settings require a fresh path/layout review. Method counts are structural only; even identical signatures do not prove equivalent behavior. Do not wholesale overwrite these files.

## Independent offline preview inventory

Rechecked staged, review-only ACpilot files: 11 Python modules parse; 14 separately named preview WAV files exactly match the isolated preview catalog. All WAVs are mono, 16-bit PCM, 48 kHz, no longer than five seconds. These are not live alert replacements, and none was copied into the candidate or production in this step.

- Branding and artwork: retain as independent assets.
- Heading and compass: supplemental, truthful telemetry; native warnings take precedence.
- Settings layout and diagnostics: read-only/offroad review; fail closed with missing telemetry, controls active or ignition state uncertain.
- Native warning renderer, live audio, driver monitoring, vehicle controls and coasting: do not change for this offline migration.

## Maintainer evidence required

Ask MVL for the supported SunnyPilot base and exact reviewed revisions, full suite results with skips, vehicle-specific safety coverage and evidence that factory stability intervention, ACC, ABS, traction control, CMBS/AEB/FCW, override, braking/cancel, actuator limits and driver monitoring are preserved. Request supported comma four update migration guidance. Existing standalone test passes do not validate the integrated combination.

Release review requires independent compatibility verification, full regression/simulation, qualified hardware and vehicle validation. Until then the production branch stays unchanged. Do not flash the validation branch.
