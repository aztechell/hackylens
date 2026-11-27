# Maix Cube WDT1 repeat

The CT-19 STOP fault-injection case passed on a physical Maix Cube.
The `0.9.0-wdtfi` image uses the firmware sources at
`dcb46d48e51b144acca08daa6bc8b96b2d66be47`. The diagnostic flag makes the
MicroPython worker stop cooperating when the runtime requests STOP. The
ordinary firmware excludes this fault injection.

| Observation | Result |
| --- | --- |
| Before STOP | HMPY acceptance passed with a normal boot. The test fixture was selected for startup. |
| Physical reset | The same UART connection recorded `WDT_READY`, STOP acknowledgement and a new boot banner 5.456 s after STOP. |
| Autostart suppression | The boot log reported WDT1 suppression 7.459 s after STOP. |
| Recovery state | HMPY reported `WDT1_RECOVERY` and `STOPPED / EXIT_NONE / run_id=0`. All four file digests matched. |
| Restoration | The original `0.9.0-uartmenu` firmware booted. Its three original user files, startup selection and Autostart OFF were restored. |

The first attempt timed out while reading the initial Autostart setting.
The runner restored the installed image before any STOP request. The second
attempt used a bounded retry for that UART command and completed the test.

The result covers the STOP branch of the WDT1 recovery configuration on
Maix Cube. The older SEN0305 experiment has its own firmware provenance.
[Normalized report](report.json) · [Continuous UART transcript](wdt-reboot.log) ·
[Diagnostic image attestation](diagnostic-attestation.json)

The raw pre-reset and post-reset HMPY reports contain the local user
file inventory. The normalized report retains the state, verdicts,
preservation checks and SHA-256 digests of those reports. The
[hardware procedure](../../../docs/WDT_HARDWARE_ACCEPTANCE.md) describes
how to reproduce the test and restore the installed image.
