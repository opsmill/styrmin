# Idea Brief: Connectivity Through the Control Plane in the Hybrid Offer

## Overview

**Status**: Ready for next step (`/speckit-specify` takes this file as the feature description)
**Date**: 2026-12-07
**Sources**: the grilling session of 2026-12-07 between Fatih Acar and the `grilling-ideas` skill, which supplied every fact about the hybrid offer and every decision below; the repository files linked in each section. Nothing in this brief about the hybrid offer comes from the repository, because the repository does not describe it.

This document is an exploration, not a specification. The glossary entries it introduces are in [`CONTEXT.md`](../../CONTEXT.md) under "Connectivity in the hybrid offer (proposed)", marked proposed and not implemented.

**Seed**: With the agent running on a remote Kubernetes cluster and the Styrmin control plane hosted separately, the control plane proxies web requests to the remote cluster, so a user can open the Infrahub UI hosted there. Extended during grilling: the control plane also carries TCP and UDP traffic to hosts on the customer's network (SSH or SNMP to a device), and applications that OpsMill hosts reach the customer's network the same way (a webhook from hosted Infrahub to the customer's GitLab, a Nornir connection to a device). Main constraint: in the hybrid offer, the remote cluster may communicate with the control plane only, so every packet passes through the control plane.

## What the Repository Already Settles

- **The server has no path into the cluster today.** The agent dials the server and Prefect (`styrminApiUrl` and `prefectApiUrl` in [`helm/agent/values.yaml`](../../helm/agent/values.yaml)), and the server never calls the agent ([`CONTEXT.md`](../../CONTEXT.md), "Recorded intent"). The server process loads no kubeconfig. A proxy therefore needs a new channel from the server into the cluster.
- **Path-prefix proxying collides.** The server mounts `/graphql`, `/assets`, `/static` and a catch-all for the frontend ([`backend/styrmin_backend/server/app.py`](../../backend/styrmin_backend/server/app.py)). Infrahub also serves `/graphql`, `/api` and `/assets`. The routing key must be a hostname.
- **A stated product boundary moves.** The [platform overview](../../docs/docs/introduction/platform-overview.md) says Styrmin "does not change how applications expose their APIs or accept traffic from external systems".
- **Today's answer for a private cluster** is a service ingress override with the `tailscale` class ([ADR-090](../adr/0090-styrmin-builds-the-ingress-of-an-external-service.md)) or a VPN.
- **Three open issues want the same server-to-cluster channel:** [#15](https://github.com/opsmill/styrmin/issues/15) (Prefect API inside the server), [#147](https://github.com/opsmill/styrmin/issues/147) (container logs) and [#462](https://github.com/opsmill/styrmin/issues/462) (observability).
- **Authorization is three roles with no per-environment scope** ([ADR-017](../adr/0017-authorization-model.md)). [#598](https://github.com/opsmill/styrmin/issues/598) was about the task manager being reachable without a login.
- **Styrmin is single-cluster by decision** ([ADR-039](../adr/0039-single-cluster-platform-scope.md)), which says multi-cluster support "is a future architectural project, not a missing feature".
- **The service kinds `tcp` and `udp` exist in the model**, but every example driver declares only `http` services. A network device is a host that Infrahub knows and Styrmin does not.

## Users and Value

- Primary user: a network engineer of the customer who operates the devices that Infrahub manages, working from outside the cluster's network.
- Secondary users: an OpsMill operator who supports a customer cluster from the control plane, and a hosted application that needs the customer's network.
- Pain today: to open the Infrahub or Prefect UI or to reach a device, they need a VPN, a Tailscale override per service plus tailnet membership, or `kubectl port-forward` with cluster credentials. A hosted application has no path to the customer's network at all.
- Better looks like: a Styrmin login is the only credential, the control plane is the only address the laptop needs, and a hosted application reaches the customer's network with no change to the application.

## User Journeys

### P1: Web interface of a service through the control plane

- Journey: a user signed in to Styrmin opens a deployment page, clicks the link of an external service, and the service's web interface loads through the control plane.
- Given a deployment of Infrahub on a remote cluster whose channel is open, and a user with a Styrmin session on a laptop that reaches only the control plane,
- When the user clicks the link of the `task-manager` service on the deployment page,
- Then the Prefect UI loads at the service's control plane address, such as `task-manager-lab.apps.styrmin.example.com`, and a request to that address without a Styrmin session is refused. The first visit goes through Styrmin's login page and comes back, because the session cookie is host-only ([ADR-016](../adr/0016-authentication-and-sessions.md)).
- Ships alone: yes. No client install. The customer adds one wildcard DNS record and one wildcard certificate for the control plane's domain.

### P2: Device access from the laptop

- Journey: a user signed in with the client connects to an environment, and their laptop then reaches the listed device ranges by their real addresses, with any protocol.
- Given an environment whose admin listed `10.20.0.0/24` and the domain `customer.internal` with its resolver, and a `READ_WRITE` user on a laptop that reaches only the control plane,
- When the user connects to that environment and runs `ssh switch01.customer.internal` and `snmpwalk 10.20.0.9`,
- Then both answer from the devices, a packet to an address outside the listed ranges never leaves the laptop through the connection, and disconnecting removes the routes.
- Ships alone: yes, after P1. It adds the client, the network gateway and the connection record.

### P3: A hosted application reaches the customer's network

- Journey: an application that OpsMill hosts sends requests to hosts on the customer's network with no change to the application.
- Given a hosted Infrahub deployment that an admin attached to the customer environment whose list holds the GitLab host and the device ranges,
- When Infrahub sends a webhook to `gitlab.customer.internal` and a Nornir task opens SSH to a device,
- Then both reach the customer's network through the control plane and the channel, and a request to an address outside the list fails inside the hosted cluster. No pod of Infrahub restarts when the attachment is set.
- Ships alone: yes, after P2. It reuses the gateway and the list and adds the attachment.

## Functional Requirements (draft)

Each requirement names the test that verifies it.

- FR-001: Users MUST be able to open the web interface of an external service through the control plane after a Styrmin login, with no network setup on their side. Test: a browser that reaches only the control plane loads the Infrahub login page.
- FR-002: `READ_WRITE` users MUST be able to reach the hosts of an environment's reachable network list from their laptop, over TCP and UDP, by real address and by name. Test: `ssh` and `snmpwalk` from such a laptop answer from a device.
- FR-003: Hosted deployments MUST reach the reachable network list of every environment they are attached to, with no restart of their pods. Test: a webhook from hosted Infrahub arrives at a host in the list after the attachment is set, and pod start times are unchanged.
- FR-004: Admins MUST be able to set, per environment, the reachable network list: ranges with ports, DNS domains and resolver addresses. Styrmin MUST refuse a resolver outside the ranges, with an error that names it. Test: a config write with a resolver outside the ranges returns that error and stores nothing.
- FR-005: Styrmin MUST end a connection within 10 seconds of logout, user deactivation, session expiry or an admin's stop, and MUST apply a shrunk list to open connections at once. Test: after `deactivateUser`, a packet from that laptop to a listed device gets no answer after 10 seconds.
- FR-006: Admins MUST be able to view every open connection of an environment, with user and start time, and close one. Users MUST be able to view and close their own. Test: the admin list shows a connection opened by another user, and closing it ends that user's SSH session.
- FR-007: Styrmin MUST refuse an attachment whose ranges overlap the hosted cluster's ranges, and the client MUST refuse a connection whose ranges overlap a local network of the laptop, each with an error that names the range. Test: an attachment with the hosted cluster's pod range is refused with that range in the error.
- FR-008: Styrmin MUST refuse deleting an environment that deployments are attached to, naming them. Test: `deleteEnvironment` on such an environment returns the attached deployment names and deletes nothing.
- FR-009: An environment clone MUST NOT copy the reachable network list, and the clone's attribution MUST say so. An environment backup MUST capture it and an environment restore MUST reapply it. Test: a clone of an environment with a list has an empty list and no gateway; a restore of a backup with a list recreates the gateway.
- FR-010: The cluster page MUST show whether the remote cluster's channel is open and, when it is not, since when. Test: stopping the agent flips the page to "disconnected since" within one status cycle.
- FR-011: The web interface of a service (FR-001) MUST keep working for a user who has not installed the client. Test: P1 passes on a laptop without the client.

## Key Entities

Expressed with existing concepts wherever one fits. The names are defined in [`CONTEXT.md`](../../CONTEXT.md).

- Cluster: existing. Gains an attribute that marks the remote cluster. Comes with the multi-cluster dependency.
- Environment config: existing. Gains the reachable network list. A config addition needs no migration ([ADR-029](../adr/0029-config-additions-via-baseconfigsection-no-migration.md)); `ip_whitelist` and `dedicated_ingress` are the precedents for admin-written network settings at this level.
- Network gateway: new internal deployment of a built-in driver, one per environment with a non-empty list. It is the cluster-side end of the channel and enforces the list. Same lifecycle as the dedicated ingress controller: created when the list is first set, redeployed when it changes, removed when the list is emptied or the environment is deleted.
- Deployment config of a hosted deployment: existing. Gains the attachment, stored by environment id as deployment references are ([ADR-075](../adr/0075-deployment-references-stored-by-id.md)).
- DeployedService: existing. Gains the computed control plane address, derived at read time like the FQDNs ([ADR-022](../adr/0022-compute-service-fqdns-at-runtime.md)), never stored.
- Connection: new record and the only new table. User, session, environment, start, end, who ended it. Live state, so it cannot be derived.
- Channel: internal, not a record. Its state is shown on the cluster page, because an admin needs to tell "the cluster is disconnected" from "the gateway is down".
- The control plane needs one new setting: its own application domain.

## Edge Cases

- Address overlap with the laptop's network or the hosted cluster's ranges: refused with the range named. No address translation in v1.
- Channel lost (the agent or the control plane restarts): connections stay recorded as open and drop packets; the cluster page shows "disconnected since"; after a fixed time Styrmin ends them with the reason "channel lost"; the client reconnects on its own before that.
- Two connections from one laptop to environments with overlapping ranges: one connection per laptop at a time; a second replaces the first after the client says so.
- Deleting an environment with attachments: refused, naming them. Stricter than the deployment reference rule of ADR-075, because the dangling side here is a running application that would lose its network path without notice.
- Large transfers (a firmware image copied to a device): allowed; sizing is SC-007; no rate cap in v1.
- Environment clone: list not copied, so a clone made to test an upgrade cannot push to production devices until an admin grants it. Backup and restore: captured and reapplied, because a restore restores the same environment.
- Shrunk list while connections are open: applied at once.

## Success Criteria (draft)

- SC-001: A user with a Styrmin login and no client opens the web interface of an external service, first-visit login included, in under 60 seconds from the click.
- SC-002: From "connected", an SSH session to a listed device opens in under 30 seconds.
- SC-003: After logout, deactivation or an admin's stop, no packet from that laptop reaches the customer's network after 10 seconds.
- SC-004: A control plane or agent restart interrupts an open connection for under 60 seconds, with no action by the user.
- SC-005: 100% of packets to an address outside the list are dropped, on the laptop and in the hosted cluster.
- SC-006: An attachment change takes effect in under 60 seconds and restarts no pod of the hosted application.
- SC-007: A 1 GB transfer from the laptop to a device completes in under 5 minutes, with one customer per control plane. This is the sizing target for the relay and for the agent's channel.
- SC-008: No engineer of the customer holds cluster credentials or a VPN account for reaching devices or application interfaces. Measured as zero such support requests.

## Constitution Alignment

Against [`dev/constitution.md`](../constitution.md):

- I, declarative reconciliation: the gateway, the list and the attachments are declared state reconciled by the agent. The connection is live state outside the loop, recorded like observed state.
- II, driver-based deployment: the gateway is a built-in driver. The laptop client is a new kind of artifact that no principle covers.
- III, layered architecture: the server gains its first data path that is neither GraphQL nor static files (proxied web requests and relayed packets). Needs an ADR that places that path and its session check.
- V, E2E on real infrastructure: the test needs a hosted cluster, a remote cluster that reaches only the control plane, and a client with elevated rights in the runner. The harness boots one vcluster today. This is the costliest test setup the project has had; the PRD must budget it.
- VII, documentation: pages for the hybrid offer, the client install, the list and the attachments.

## Governance Gates Crossed

- [x] Database or migration change: the connection table, and the remote cluster attribute.
- [x] GraphQL schema change: environment config input for the list, deployment config input for attachments, the control plane address on `DeployedService`, the channel state on `Cluster`, and the operations to open, list and close connections.
- [x] New dependency: the tunnelling component in the agent and the server; the laptop client as a shipped artifact.
- [x] CI/CD change: building and signing the client for macOS, Windows and Linux; a two-cluster E2E with an elevated client.
- [x] Authentication or authorization change: connections bound to sessions, and the role rules below.

Role rules:

- Open a web interface through the control plane: any user with a session. The application then gates with its own login.
- Connect a laptop to an environment: `READ_WRITE`. SSH to a device is a write capability on the customer's network.
- Set the list, attach or detach a hosted deployment, view and close any connection: `ADMIN`, the role that sets `dedicated_ingress`.
- View and close one's own connections: any role.

Known limitation: a `READ_WRITE` user can connect to every environment that has a list. A per-environment grant is the follow-up that ADR-017 names as the next step when three roles are too coarse.

## Assumptions

- The remote cluster allows outbound connections only, so the agent opens the channel and keeps it open, and every packet transits the control plane. No third-party relay, no direct path between laptop and cluster.
- One control plane serves one customer, so the relay is sized for one customer's traffic.
- Both sides are Styrmin clusters managed by one control plane: a hosted cluster next to the control plane and the customer's remote cluster.
- The client creates a virtual network interface on the laptop, so it needs an installer and elevated rights on macOS, Windows and Linux, and on Windows a kernel driver. It is a new artifact, not a `styrminctl` subcommand, because `styrminctl` is a Python program. This is the largest cost item of the idea.
- The customer's network has internal names, such as `gitlab.customer.internal`, that must resolve through the connection.
- The control plane is a single point of failure for device access; SC-004 bounds the interruption.
- "The control plane proxies" means the control plane relays every packet. Brokering a direct path was rejected because of the hybrid offer constraint.

## Out of Scope (v1)

- Open relay to any host the agent can reach.
- Per-user or per-group scoping of which environments a user may connect to.
- Address translation when a customer range overlaps the laptop's or the hosted cluster's ranges.
- Per-connection rate caps.
- Traffic from the customer's network toward the hosted application, such as a device sending traps to hosted Infrahub or GitLab calling the Infrahub API. The hosted application keeps its own public address for that.
- Trust of the customer's private certificate authority inside the hosted application.
- Container logs (#147), the Prefect API inside the server (#15) and observability (#462). They can reuse the channel later and stay separate features.
- Multi-cluster support itself. It is a dependency, not part of this idea.
- A single local port per target as the access model. Rejected in favor of network-level access, so that UDP works and the idea is not blocked.

## Dependencies

- Multi-cluster support, which revisits [ADR-039](../adr/0039-single-cluster-platform-scope.md) and adds the remote cluster attribute. The PRD must state whether it ships first or inside this feature.

## Open Questions

- [NEEDS CLARIFICATION: when a service has both a readable host on the cluster's ingress and a control plane address, which one does the link on the deployment page open?]
- [NEEDS CLARIFICATION: does multi-cluster support ship before this feature or inside it?]
- [NEEDS CLARIFICATION: does the hybrid offer ever put several customers on one control plane? The brief assumes one per customer.]

## Decision Log

Each decision was confirmed by Fatih Acar during the session of 2026-12-07.

| Question | Decision |
|----------|----------|
| Who is the primary user? | A network engineer of the customer, outside the cluster's network; an OpsMill operator is secondary. |
| Which destinations are reachable? | Every `scope: external` service of a deployment, plus the devices an admin lists per environment. No open relay. |
| What is P1? | The web interface of one service through the control plane, by hostname under the control plane's domain. |
| One local port per target, or network-level access? | Network-level access, so that UDP works and the idea is not blocked. |
| Must traffic pass through the control plane? | Yes. In the hybrid offer the remote cluster may communicate with the control plane only. |
| How long does a connection live? | Bound to the Styrmin session; logout, deactivation, expiry, an admin's stop or the loss of the channel ends it. |
| Do hosted applications use the same path? | Yes, through an attachment set by an admin, with no login and no session. |
| Does one control plane manage two clusters? | Yes. The idea depends on multi-cluster support. |
| Must internal names resolve? | Yes. The admin lists the domains and resolvers next to the ranges. |
| Is the gateway per environment, and is the connection the only new record? | Yes to both. |
| Does a clone inherit the list? | No. The admin grants device access to the clone as to any new environment. |
| Is 1 GB in 5 minutes the right transfer target? | Yes, with one customer per control plane. |
| Which role may do what? | Web interface: any session. Connect: `READ_WRITE`. List, attachments, any connection: `ADMIN`. |
| Add the glossary entries to `CONTEXT.md`? | Yes, marked proposed and not implemented. |

## Next Step

Run `/speckit-specify` with this file as the feature description. The specification should settle the three open questions and state where the multi-cluster dependency ships.
