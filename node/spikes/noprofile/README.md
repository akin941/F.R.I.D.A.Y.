# noprofile: signing FridayNode without a provisioning profile

Throwaway spike for Phase 23 D12. The question, results and proposed amendment
are in `docs/adr/ADR-013-friday-node-protocol.md` ("Implementation notes —
no-profile signing spike"). Not friday-node; test bundle id
`dev.friday.noprofile-spike`.

```bash
FRIDAY_NODE_TEAM_ID=<Personal Team ID> ./run.sh
# adds the TCC part, using the grants PTSpike already holds (read only):
FRIDAY_NODE_TEAM_ID=<...> FRIDAY_NODE_SPIKE_BUNDLE_ID=<PTSpike bundle id> ./run.sh
```

- `Probe.swift`: one Keychain / Secure Enclave / TCC operation per run, with
  Keychain interaction off, so a call that would show a dialog fails instead.
- `make-app.sh`: bundles and signs one variant by hand, with no profile.
- `run.sh`: the matrix, then deletes its Keychain items and files. It does not
  cover the expired-profile and `xcodebuild` results; those were made by hand.
- `watchdog.sh`: 2.5 GB footprint, time and 12 GB free-disk limits.

It uses only Keychain items of service `p23-signing-spike`, installs nothing in
`/Applications`, and prints neither the Team ID nor the certificate name.
