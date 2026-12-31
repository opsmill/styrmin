# Grilling record: replace Prefect with Stafett

**Date**: 2026-12-28
**Answered by**: Claude. The requester asked Claude to answer the questions itself and to record the answers.
**Sources**: the request, [the agent-without-Prefect pull request](https://github.com/opsmill/styrmin/pull/661), `specs/agent-without-prefect/`, the source code of Styrmin and of [Stafett](https://github.com/opsmill/stafett)

## Scope

**1. Is this a change of the agent only, as in the pull request, or of the server too?**
Both. The request says to replace Prefect completely. When only the agent changes, an operator still installs and upgrades a Prefect server, its database and a task worker.

**2. Which parts of the pull request stay?**
- The seven kinds of agent work, their arguments and results.
- The Monty sandbox that runs driver hooks, and its primitives.
- The component profiles, the `styrmin-agent` identity and one top-level operation for each deployment.
- The recovery rules for Velero backups and restores.

**3. Which parts of the pull request go?**
The lease table, the claim, renew, complete, checkpoint and observe mutations, the polling loop, the sweeper and the code that searches for holders whose Prefect flow run ended. Stafett does this work.

**4. What is not in scope?**
- Running backup schedules automatically. The current code stores a schedule and never starts it.
- A page in the web interface that lists Stafett runs. Users view tasks and steps, as today.
- Several clusters for one installation.

## Users

**5. Who notices the change?**
- A platform operator: fewer pods to install, size and monitor, and one database.
- A driver author: nothing changes in `actions.py`.
- A user who deploys, upgrades, backs up or restores: the same requests and the same steps. Work continues after a server or an agent restarts, or fails with an error that says why.

**6. Who loses something?**
An operator who uses the Prefect web interface to read logs of a flow run. The logs move to the server and agent pods, and the steps of each task stay in Styrmin.

## Success

**7. How do we know that it worked?**
- No Prefect package, container, database or setting remains in Styrmin.
- A server that restarts during an upgrade, a backup or a restore does not lose it.
- An agent that dies during an upgrade ends the task as failed, and the deployment accepts a new request.
- Driver code still runs only in Monty.

## Fit with the existing system

**8. Why Stafett and not the lease code of the pull request?**
The pull request contains about 3,000 lines of lease, claim, sweep and recovery code that Styrmin would have to maintain. The requester called the pull request too large to merge and asked for a framework that keeps the code clear.

**9. Where does the server worker run?**
In the API server process. See decision D3 in [research.md](research.md).

**10. What can fail with one process?**
A restart of the API server interrupts server workflows. Each workflow is therefore written so that Stafett can execute it again. See decision D4.

**11. What does the agent see of the database?**
Nothing. It connects to the API server over HTTPS, as before.

## Rules of the repository that need a change

**12. Which non-negotiable rules does this touch?**
- Constitution, section III: "Server-side workflows MUST use Prefect". It must name Stafett. The version of the constitution increases.
- "Ask first" items of `AGENTS.md`: a database change, a GraphQL change, a new dependency and a change of the CI workflows. The requester delegated these decisions. Each one is in [research.md](research.md).

## Questions that the requester has to answer later

- Which licence does Stafett get, and does its repository become public? `opsmill/styrmin` is public and `opsmill/stafett` is private, so a person without access to Stafett cannot build Styrmin.
- Who maintains Stafett? Its documentation calls it a prototype.
