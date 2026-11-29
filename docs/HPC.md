# Manual scheduler snapshots

The private dashboard supports an opt-in HPC machine type. A click requests one
fixed scheduler snapshot; page refresh and idle bridge polling do not query SSH.
The service accepts no command, host, URL, account or profile parameters. It only
queues an operation and validates a bounded result from that machine's credential.

The downloadable Windows bridge uses the optional locally installed Yun
Tianhe adapter. Yun scripts, an operator-authorized local profile, pinned host
identity and locally protected credentials must already be configured; none are
distributed in this repository. Without them the bridge reports unavailable.
This adapter is optional and is not a generic remote-shell interface.

The fixed Slurm snapshot uses the remote login user's identity (getpass.getuser),
never a hardcoded account. It summarizes that user's jobs and account limits.
Partition summary covers visible partitions by default; an administrator may set
ENDNOTE_HPC_PARTITION in the remote noninteractive environment to narrow it. HTTP
callers cannot select the account or partition. The tianhe_snapshot operation
identifier is retained for protocol compatibility.

Results contain at most 40 bounded job rows and numeric resource counts. Failed
queries do not invent values and preserve the previous successful snapshot.
Snapshot age is distinct from bridge connectivity. Duplicate clicks share the
pending request; claiming is one-shot, stale results are rejected and retries
cannot repeat an already claimed SSH query. Subprocesses stay hidden on Windows.
A private bridge config downloaded for a machine must not be committed or shared.

After a successful authorized query, the optional local Yun observer helper may
wake only previously registered read-only observers under their existing recovery
contracts. This does not submit scheduler jobs, register new experiments, or grant
permission to recover arbitrary tasks. Failed queries never trigger this helper.
