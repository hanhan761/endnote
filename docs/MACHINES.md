# Optional machine monitoring

Reference layouts: [Beszel](https://github.com/henrygd/beszel), [Glances](https://github.com/nicolargo/glances). The implementation is native endnote code with no added runtime dependencies.

A recipient-private dashboard can enroll up to 12 machines, with independent hashed bearer credentials. The enrollment response privately includes a configured script. No credential appears in read responses. Machine credentials can only submit bounded numeric telemetry for their own ID. Existing experiment credentials do not enroll or read machines. Management is scoped by the random dashboard token; keep that link private. Disable/enable is reversible and independent of experiment reminders.

The collector targets one report per second; machine cards use a lightweight one-second read endpoint while experiment rows remain on five-second polling. Reports are limited to 90 per minute per machine; enrollment to six per hour per recipient. Global machine cap: 2000. Payload uses the existing 16 KiB body bound, finite numbers, capacity bounds, at most eight GPUs and no URLs or executable fields. Only one latest snapshot is retained. No metric history or automatic resource email alerts are added.

The collector reads local proc/sysfs counters on Linux or standard Windows memory/CPU APIs. The only child command is fixed NVIDIA telemetry via nvidia-smi, without a shell, with a four-second timeout and hidden Windows subprocesses. It targets one sample and report per second, retries with bounded backoff and stops on revoked credentials. It opens no server port and sends no files, process list, IPs or commands. CPU temperature is optional and currently Linux-only; NVIDIA GPU temperatures require the driver utility. Missing metrics are null rather than fake zero.

UI: responsive equal-style machine cards replace the top task summary. CPU/GPU/memory/disk dials, temperature and GPU per-device details; waiting, online, offline after 90 seconds, and disabled states. Task status counts stay in filter tabs. No collector means a small opt-in prompt. Synthetic DOM tests and optional browser fixtures cover the interface.

Collectors aggregate mounted local disks with filesystem deduplication, excluding memory/network/image filesystems; Windows counts fixed disks.

Build/test/package locally using the full [release workflow](../deploy/README.md).
Collector configuration is downloaded privately and run only on an authorized machine.
Keep previous releases and private state backups; no collector is installed automatically.

An optional [manual scheduler snapshot](HPC.md) bridge supports click-to-query HPC machines.
