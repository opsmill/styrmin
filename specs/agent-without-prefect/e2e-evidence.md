# E2E evidence: Agent without Prefect

Each entry records the node id, the command, the time (ISO 8601, UTC), the
vCluster and kubeconfig, and the verbatim result line.

## Chunk 6 (T033 to T041, agent runtime and token wiring): smoke run, blocked

- Node: `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]" -v -s --pdb`
- Result: not run to the test body. Three attempts failed in the session fixtures,
  before Styrmin was installed, for reasons on the host:
  1. 2026-12-20T23:14Z, `/tmp/pytest-of-ubuntu/pytest-128/vcluster0/kubeconfig`:
     `TimeoutError: service chart-server in default has no ready endpoints`.
     kube-flannel crashed with `Failed to check br_netfilter: stat
     /proc/sys/net/bridge/bridge-nf-call-iptables: no such file or directory`.
     Fixed on the host with `sudo modprobe br_netfilter`.
  2. 2026-12-20T23:17Z, vCluster `pytest-20b6454e-afdf-4aa0-836d-65e506f7b993`,
     `/tmp/pytest-of-ubuntu/pytest-129/vcluster0/kubeconfig`:
     `TimeoutError: service git-server in default has no ready endpoints`. The
     node had the taint `node.kubernetes.io/disk-pressure:NoSchedule`; the host
     disk was 90 % full (21 GB free of 193 GB).
  3. 2026-12-20T23:19Z, vCluster `pytest-9289f540-4e48-49c1-b22e-c00c825e82a2`,
     `/tmp/pytest-of-ubuntu/pytest-130/vcluster0/kubeconfig`, after pruning the
     Docker build cache (29 GB free, 86 %): `TimeoutError: service chart-server
     in default has no ready endpoints`, pods evicted, `DiskPressure True`.
- Status: blocked by host disk space. Not known whether the agent pod
  authenticates in a live install; the unit tests of the client, status
  reporter, operator context fetch and Helm rendering pass.
