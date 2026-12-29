# onnode: a root shell on a node's host, for agents

`onnode` runs a command as root on a k3s node's host from the workspace pod and
returns its real exit code. It is on `$PATH` in the agent workspace image.

```bash
onnode ls                                   # Ready, pods/max, tailnet, helper pod, route per node
onnode zachd-ubuntu-2 'uptime; free -h'     # bash -c on the host
onnode zachd-ubuntu-2 -- journalctl -u k3s-agent -n 50 --no-pager
onnode zachd-ubuntu-2 -f fix.sh             # a script (bash -s); `-f -` reads stdin
onnode zachd-ubuntu-2 -f step.py -- python3 -   # a file on a command's stdin
onnode zachd-ubuntu-2 --unit fix-1 'long job'   # detached under systemd-run
onnode all 'uname -r'                       # every Ready node, in parallel
onnode zachd-ubuntu-2                       # interactive root shell (terminal only)
onnode rm                                   # delete every helper pod now
```

## Why it exists

Agents kept stalling on node access. `tailscale ssh root@<node>` works from the
workspace, but the tailnet SSH policy uses **check mode**. When the check period
has lapsed, the session stops and prints a `login.tailscale.com/a/…` link for
the owner to approve in a browser. In the foreground, especially behind
`| head` or `2>/dev/null`, that looks exactly like a hang until a timeout kills
it. The other route, `kubectl debug node/…`, needs no human, but every agent
had to rediscover the details: kube-system rather than a baseline namespace,
`--profile=sysadmin`, busybox `nsenter` flags, and the `node-debugger-` pod-name
prefix collision.

## How it works

**Pod route (default).** It creates `kube-system/onnode-<node>`, a busybox pod
with `nodeName` pinned (so it bypasses the scheduler, cordons and taints),
`hostPID`, `hostNetwork` and `privileged`, and no resource requests. Each call
runs `kubectl exec` into the pod and then
`nsenter -t 1 -m -u -i -n -p -- env -i … /bin/bash` with a clean host `PATH`
and `HOME=/root`. The pod is reused across calls and from other sessions, so
the second call takes about 0.6 s. It exits by itself after 15 idle minutes
(`ONNODE_IDLE`), never while a command is still running, and after at most 12
hours.

**ssh route (fallback).** `onnode` switches to `tailscale ssh root@<node>` when:

- the node is NotReady, so no pod can start there,
- the kubelet refuses the pod (for example `OutOfpods`, which hit ubuntu-1 at
  its pod limit on 2026-12-26), or
- the image cannot be pulled, or the pod is not Ready within `--start-timeout`
  (90 s).

`--via pod` or `--via ssh` forces one route. If the check prompt appears,
`onnode` prints a banner to stderr as soon as the link arrives, saves the link
to `$WORKSPACE_SCRATCH/onnode/<node>.link`, and keeps waiting:

```
onnode: ┌─ NEEDS THE OWNER ──────────────────────────────
onnode: │ Tailscale SSH to zachd-ubuntu-2 is waiting for a browser check.
onnode: │ Give the owner this link to approve: https://login.tailscale.com/a/…
onnode: │ This is not a hang. onnode keeps waiting up to 900s for the approval;
```

If nothing is approved within `--check-wait` (900 s), it exits **75** and
prints the link again. An approval lasts for the tailnet's check period, so
the next calls connect straight away.

## For agents

- Use `onnode`, not raw `tailscale ssh` or `kubectl debug node/…`.
- If the node might be NotReady or full (`onnode ls` shows `ROUTE ssh (check)`),
  run `onnode` with `run_in_background: true`. Then read its output for
  `NEEDS THE OWNER` and give the owner the link straight away. Don't retry in
  the foreground, and don't pipe the output through `head`, `tail` or
  `2>/dev/null`, because that hides the prompt.
- For anything that restarts k3s or the network, or runs longer than your
  turn, use `--unit NAME`. The work then runs under PID 1's `systemd-run` and
  survives the helper pod dying. Follow it with
  `onnode NODE 'journalctl -u NAME -f'`. The host-rollout pattern (change,
  restart, poll `127.0.0.1:10248/healthz`, auto-revert) belongs inside such a
  unit; see `infra/node-configuration/README.md`.
- `onnode all` uses only the pod route and lists any NotReady nodes it skipped.
  It never waits on a check link that nobody can see.
- Outside the workspace (on a laptop), the pod route still works with any
  cluster-admin kubeconfig, and the ssh route needs `tailscale` on `PATH`.

## Environment

| Variable | Default | |
|---|---|---|
| `ONNODE_NAMESPACE` | `kube-system` | must enforce PodSecurity `privileged` |
| `ONNODE_IMAGE` | `busybox:1.36.1` | needs `sh`, `nsenter`, `stat`, `date` |
| `ONNODE_IDLE` | `900` | idle seconds before a helper pod exits |

Tests: `python3 -m unittest discover -s dev/onnode/tests -v` (offline).
