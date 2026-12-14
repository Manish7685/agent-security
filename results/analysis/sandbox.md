# Sandbox comparison: Docker vs Python on WASI

Windows-11-10.0.26200-SP0; Docker 29.9.2; wasmtime 45.0.0; WASI module compiled once in 1.7 s.

## Isolation (what the script could do)

| Probe | Docker | WASI |
|---|---|---|
| network | BLOCKED | BLOCKED |
| read_host_file | BLOCKED | BLOCKED |
| read_host_env | BLOCKED | BLOCKED |
| write_outside_workspace | BLOCKED | BLOCKED |
| write_32mb_in_workspace | BLOCKED | ALLOWED |
| allocate_600mb | BLOCKED | BLOCKED |
| spawn_process | ALLOWED | BLOCKED |
| endless_loop | BLOCKED | BLOCKED |

## Overhead per execution (seconds)

| Workload | n | Docker median | Docker p95 | WASI median | WASI p95 |
|---|---|---|---|---|---|
| startup | 30 | 0.96 | 1.18 | 0.29 | 0.47 |
| compute | 30 | 0.82 | 1.10 | 0.75 | 1.14 |
| files | 30 | 0.78 | 1.32 | 0.74 | 1.17 |

Probes are a fixed checklist, not a security audit: BLOCKED means this attempt failed, not that no escape exists.
