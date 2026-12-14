# Third-party notices

Some profiles in this folder are derived from test data in **Oxidized** (https://github.com/ytti/oxidized), **ntc-templates** (https://github.com/networktocode/ntc-templates) or **Unicon** (https://github.com/CiscoTestAutomation/unicon.plugins), all licensed under the Apache License 2.0. A copy of the license is in `LICENSE-APACHE-2.0.txt`.

The derived profiles were modified:

- converted to the console simulator's profile format;
- hostname and chassis serial replaced with the `{hostname}` and `{serial}` placeholders;
- IPv4 addresses mapped to 192.0.2.0/24;
- secrets and keys removed;
- contributor annotations removed.

The `provenance` block in each profile records its source and what changed.

| Profile | Source |
|---|---|
| `c9200l-24p-4g.json` | Oxidized commit d4cf779, `spec/model/data/ios#C9200L-24P-4G_17.09.04a#simulation.yaml`. Console login dialog from Unicon commit 21be74d, `src/unicon/plugins/tests/mock_data/iosxe/iosxe_mock_cat9k.yaml` |
| `n9k-c93180yc-fx3.json` | Oxidized commit d4cf779, `spec/model/data/nxos#C93180YC-FX3J_10.4.5#simulation.yaml`. Console login dialog from Unicon commit 21be74d, `src/unicon/plugins/tests/mock_data/nxos/nxos_mock_data.yaml` |
| `qfx10002-72q.json` | Oxidized commit d4cf779, `spec/model/data/junos#qfx10002-72q_23.4R2.13#simulation.yaml` (console login text added from default Junos behavior) |
| `dcs-7050sx3-48yc8.json` | Oxidized commit d4cf779, `spec/model/data/eos#DCS-7050SX3-48YC8_4.29.2F#simulation.yaml` (console login text added from default EOS behavior) |
| `aoscx-6300m-48g-4sfp56.json` | Oxidized commit d4cf779, `spec/model/data/aoscx#6300M-48G-4SFP56_10.13.1101#simulation.yaml` (console login and error text added from default AOS-CX behavior) |
| `fortigate-60f.json` | ntc-templates commit d0f5c62f8d, `tests/fortinet/get_system_status/fortinet_get_system_status_7.4.8.raw` (prompt, login and error text added from default FortiOS behavior) |

`c3560cg-8tc.json`, `slc9016-16u-16e.json`, `slc8032.json`, `emg7500.json` and `sm24tbt4xpa.json` were captured from lab hardware with the capture kit and scrubbed (hostname, serial numbers, MAC and IP addresses, device IDs, user names, secrets). No third-party license applies to them.

Vendor copyright lines that appear inside command output (for example in `show version`) are part of the recorded device output and are kept as recorded.
