# endnote

Deploy only to an explicitly authorized target after verifying its identity.
Never infer production access or a deployment target from this public repository.
Use hidden noninteractive child processes on Windows. Build/test/package locally;
production activates a checksum-verified immutable release.
Never commit credentials, databases, logs, real recipient addresses, or populated env files.
Public callers submit declarative rules and experiment events, never executable code,
URLs to fetch, or server commands.
Run `python -m unittest discover -s tests -v` before publishing.
