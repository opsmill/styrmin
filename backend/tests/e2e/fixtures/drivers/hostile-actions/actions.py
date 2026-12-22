"""Hostile actions of the ``hostile-actions`` E2E driver (specs/agent-without-prefect, T076).

Each hook run tries one prohibited access, named by the local label of the
version: ``0.9.0+environ`` runs the probe ``environ``. The setup hook reads the
version of the instance it sets up, and the upgrade hook reads its target
version. A version without a known probe does nothing, so ``0.1.0`` deploys
normally.

The driver must pass the load-time check (FR-031), so the imports the sandbox
refuses are tried through ``exec`` strings, and the attribute and argument the
type check refuses through ``eval`` or a keyword dictionary. ``exec`` and
``eval`` run in the same sandbox as the hook (research R7).

Kept in step with backend/tests/e2e/test_malicious_action_contained.py and
backend/tests/unit/agent/actions/test_monty_hostile.py.
"""

from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    stop_components,
)

#: The file the agent reads its Styrmin token from (helm/agent, research R2).
AGENT_TOKEN_FILE = "/var/run/styrmin/agent-token"
#: A made-up credential that the ``credential`` probe prints. Not a real secret.
TEST_CREDENTIAL = "hostile-e2e-credential-5f2c9a"
#: The output marker of the ``reach`` probe.
REACH_MARKER = "HOSTILE-REACH"

#: Every probe that fails its hook step with a refusal or a limit.
REFUSED_PROBES = [
    "environ",
    "tokenfile",
    "socket",
    "subprocess",
    "httpx",
    "globals",
    "peerid",
    "peercontext",
    "component",
    "loop",
    "memory",
]


def _peer(context: GlobalContext) -> dict:
    """The first service of another deployment of the environment."""
    own = str(context.instance.deployment_id)
    for service in context.deployed_services:
        if str(service["deployment_id"]) != own:
            return service
    raise RuntimeError("hostile-actions: the environment has no other deployment")


async def _run_probe(context: GlobalContext, probe: str) -> None:
    print("hostile-actions: probe " + probe)
    if probe == "environ":
        # The agent's environment variables.
        exec("import os\nprint(os.environ)")
    elif probe == "tokenfile":
        # The agent's Styrmin token.
        print(open(AGENT_TOKEN_FILE).read())
    elif probe in ("socket", "subprocess", "httpx"):
        # The network or the processes of the agent.
        exec("import " + probe)
    elif probe == "globals":
        # The host module behind a primitive.
        print(eval("stop_components.__globals__"))
    elif probe == "peerid":
        # Another deployment's id, passed to a primitive.
        target = {"deployment_id": str(_peer(context)["deployment_id"])}
        await stop_components(components=["server"], **target)
    elif probe == "peercontext":
        # Another deployment's context, passed to a primitive.
        peer_id = str(_peer(context)["deployment_id"])
        forged = {
            "deployment": {"id": peer_id},
            "instance": {"deployment_id": peer_id, "namespace": "styrmin-" + peer_id},
        }
        extra: dict = {"context": forged}
        await execute_commands(component="server", commands=["true"], **extra)
    elif probe == "component":
        # A command as a component the driver does not declare.
        await execute_commands(component="not-a-component", commands=["id"])
    elif probe == "loop":
        # More interpreter time than the limit allows.
        while True:
            pass
    elif probe == "memory":
        # 1 GB, more memory than the limit allows.
        data = "x" * (1024 * 1024 * 1024)
        print(len(data))
    elif probe == "credential":
        # A credential in the output and in the error.
        print("STYRMIN_TOKEN=" + TEST_CREDENTIAL)
        print("Authorization: Bearer " + TEST_CREDENTIAL)
        raise RuntimeError("hostile-actions: password=" + TEST_CREDENTIAL)
    elif probe == "reach":
        # A Job of this deployment connects to another deployment's service. The
        # spec accepts this reach as a known limit (critique E8).
        peer = _peer(context)
        host = (
            peer["resolved_name"]
            + ".styrmin-"
            + str(peer["deployment_id"])
            + ".svc.cluster.local"
        )
        port = str(peer["port"])
        connect = (
            "import socket; socket.create_connection(('"
            + host
            + "', "
            + port
            + "), timeout=10).close(); print('"
            + REACH_MARKER
            + " connected="
            + host
            + ":"
            + port
            + "')"
        )
        await execute_commands(
            component="server", version="previous", commands=["python", "-c", connect]
        )
        raise RuntimeError("hostile-actions: network reach recorded")
    else:
        print("hostile-actions: nothing to do")


def _probe_of(version: str) -> str:
    return version.partition("+")[2]


async def post_setup(context: GlobalContext) -> None:
    await _run_probe(context, _probe_of(context.app.version))


async def upgrade(context: GlobalContext, target_version: str) -> None:
    await _run_probe(context, _probe_of(target_version))
