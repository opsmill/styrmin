---
title: Load a driver
sidebar_position: 2
description: Load an application driver into Styrmin from a local directory or from a public or private git repository.
---

## Load a driver

Before you deploy an application, load its driver: Styrmin registers an
**application driver version** for it. Styrmin does not use a driver on
disk until you load it. Loading parses the specification, validates the
chart reference, and adds a database row that deployments can pin.

There are two ways to load a driver:

| Source | Use it when… |
|--------|--------------|
| **Local directory** | The driver is at a path in the Styrmin server container (the bundled examples, drivers you are developing locally, or drivers you add to your own image). |
| **Git repository** | The driver is in a public or private git repository, at its root or in a driver directory, and Styrmin fetches it from there. Styrmin pins the version to the commit at the tip of the requested branch. |

Both create an application driver version in the database that a
deployment can reference.

### From a local directory

The Styrmin server reads the driver from a path **inside its own
container**, not from your machine. The official image includes the
bundled examples at `/styrmin/drivers/<name>`. Load them with:

```shell
uv run styrminctl drivers load-local-version /styrmin/drivers/infrahub
uv run styrminctl drivers load-local-version /styrmin/drivers/semaphore
```

To load a driver you wrote, put it at a path in the server container and
give that path to `load-local-version`. The agent does not need the
driver: Styrmin stores the text of `actions.py` with the driver version
(see
[Actions of a driver loaded from a local directory](#actions-of-a-driver-loaded-from-a-local-directory)).
The Styrmin Helm charts have no value that mounts a volume of drivers
into the server. In a Helm install, build an image `FROM` the Styrmin
image with your drivers copied into `/styrmin/drivers/`, and run the
server with it. The local demo builds the Styrmin
image from the working tree, so the image includes everything under
`driver/examples/` at `/styrmin/drivers/`. The `docker compose`
dev stack mounts `driver/examples/` at `/styrmin/drivers/` into the
server container and the agent container.

The command calls the `loadLocalApplicationDriverVersion` GraphQL
mutation with the path in the container.

#### Actions of a driver loaded from a local directory

When a driver that declares actions is loaded, from a local directory or
from git, Styrmin checks `actions.py` and stores its text with the
driver version. The Styrmin agent runs each hook from that stored text in
its action sandbox, so:

- the agent pod does not need the driver files at the path;
- an edit of `actions.py` at the path after the load has no effect on
  the driver version. Load the driver again to get a new driver version
  with the edited file;
- `actions.py` cannot import other files of the driver directory, such
  as a `helpers.py`.

The load refuses an `actions.py` that the agent cannot run with
`INCOMPATIBLE_DRIVER_ACTION`. See
[Create a driver](./creating-a-driver.md#checks-when-the-driver-is-loaded)
for the check, and
[Migrate driver actions to the sandbox format](./migrating-driver-actions.md)
for a driver written for the earlier Prefect format.

An action's `image:` field has no effect: the agent runs every hook in
its sandbox in the agent pod, not in a container of that image.

#### A driver version without a stored `actions.py`

```text
Driver version my-app 1.0.0@a1b2c3d declares the action upgrade for the upgrade hook, mode core, but Styrmin has not stored its actions.py, so the hook cannot run. Load the driver again: styrminctl drivers load-local-version /styrmin/drivers/my-app. Then request the change again; a deployment whose creation failed must be deleted and created again.
```

A driver version loaded by a Styrmin release that did not store
`actions.py` has none, so its hooks cannot run. The step of the hook and
mode fails with `ACTION_SOURCE_MISSING`; the hook is never skipped. The
message gives the command that loads the driver again:
`load-local-version` with the path, or `load-version` with the
repository, the branch and the driver directory.

An upgrade request finds this error when it plans the change, before it
changes the deployment. It returns a failed task, and the deployment
keeps its application version and driver version. The error is on the
step of the hook and mode: "Run the upgrade hook", "Run the upgrade
pre-hook" or "Run the upgrade post-hook".
`styrminctl deployments update-version` and `styrminctl deployments apply`
print the task id and the error and exit with code 1:

```text
failed my-app: task <task-id> failed: Driver version my-app 1.0.0@a1b2c3d declares the action upgrade for the upgrade hook, mode core, but Styrmin has not stored its actions.py, ...
```

`apply --wait` reports the failure at once and does not wait for the
deployment. In the SDK, `client.deployments.apply` returns an outcome
with `action="failed"`, the task id as `task_id` and the same reason as
`failure_reason`. `client.deployments.update_version` returns the failed
task, with the error as its `message`, and does not raise.

To fix it:

1. Run the command in the message. When the driver's `actions.py` uses
   the earlier Prefect format, the load fails with
   `INCOMPATIBLE_DRIVER_ACTION`: migrate it first (see
   [Migrate driver actions to the sandbox format](./migrating-driver-actions.md)).
   When the driver's files or commit changed since the driver version
   was loaded, the load creates a new driver version; use that version.
2. Request the change again. For an upgrade, send the same request. For a
   create that failed, delete the deployment and create it again.

#### Output and errors of an action on its hook step

The hook step holds the end of what the hook printed and of the output
of its commands: the last 200 lines, at most 64 KiB. When the hook
fails, the step's error holds the reason. Before Styrmin writes them, it
replaces these parts with `<redacted>`:

- the credentials that the running operation holds;
- the user name and password in a URL, such as `https://user:password@host`;
- the credential after `Bearer` or `Basic`;
- the value after `=` or `:` of a key whose name contains `password`,
  `passwd`, `secret`, `token`, `api_key`, `private_key` or `credential`.

A secret written in any other form stays in the output. Every signed-in
user who can read the task can read it, so do not print secrets in an
action.

### From a git repository

A load from git takes the repository URL, the branch and, optionally, the
driver directory: the folder of the repository that holds the driver's
`driver.styrmin.yml`, `values.j2.yml` and `actions.py`, given as a path
relative to the repository root. Without a driver directory, Styrmin
reads the driver from the repository root:

```shell
uv run styrminctl drivers load-version \
  https://github.com/your-org/styrmin-drivers.git \
  main
```

Styrmin clones the whole repository, records the commit at the tip of the
branch, and reads `driver.styrmin.yml` from the driver directory, or from
the repository root when no driver directory is given. A load fails when
that folder holds no `driver.styrmin.yml`.

The CLI calls the `loadRemoteApplicationDriverVersion` GraphQL mutation
with the `repositoryUrl`, `branch` and `driverDirectory` arguments. The
mutation needs the `ADMIN` role.

#### Loading a driver from a driver directory

A repository can hold several drivers, each in its own driver directory,
for example `drivers/infrahub/` and `drivers/semaphore/`. To load one of
them, give its driver directory:

```shell
uv run styrminctl drivers load-version \
  https://github.com/your-org/styrmin-drivers.git \
  main \
  --driver-directory drivers/infrahub
```

The command prints `Driver directory: drivers/infrahub` after the commit
SHA. See [`drivers load-version`](../reference/styrminctl.md#drivers-load-version--load-a-driver-version-from-git)
for the full output.

From the Python SDK, pass `driver_directory` to `drivers.load_version`:

```python
from styrmin_sdk import StyrminClient

async with StyrminClient(server_address="https://styrmin.example") as client:
    version = await client.drivers.load_version(
        "https://github.com/your-org/styrmin-drivers.git",
        "main",
        driver_directory="drivers/infrahub",
    )
    print(version.driver_directory)  # drivers/infrahub
```

A refused or failed load raises `OperationFailedError` with the server's
message and the error's `extensions`; see
[Python SDK errors](../reference/python-sdk-errors.md). A load with a driver directory needs a Styrmin server that
accepts the `driverDirectory` argument; an older server makes the SDK
raise `IncompatibleServerError`, and `styrminctl` prints it as an error.
A load without a driver directory works against older servers too.

From the GraphQL API, pass the `driverDirectory` argument:

```graphql
mutation {
  loadRemoteApplicationDriverVersion(
    repositoryUrl: "https://github.com/your-org/styrmin-drivers.git"
    branch: "main"
    driverDirectory: "drivers/infrahub"
  ) {
    id
    sourceCommitSha
    driverDirectory
  }
}
```

In the UI, open the Drivers page, select "Load driver", and on the
"Git repository" tab fill in "Repository URL", "Branch" and
"Driver directory (optional)". Leave the driver directory empty to load
from the repository root. While the server clones the repository, the
button shows "Cloning repository…". When the server refuses the load, the
drawer keeps the values you entered and shows the server's message: under
the "Driver directory" field when the message is about the driver
directory, and at the top of the drawer otherwise. The drawer refuses the
web address of a folder or a file, such as
`https://github.com/your-org/styrmin-drivers/tree/main/drivers/infrahub`
or a GitLab `/-/tree/` link, before it calls the server, and names the
repository URL to enter instead; enter the folder as the driver
directory.

The `driverDirectory` field of the application driver version returns
the driver directory, or null for a load from the repository root and for
a local driver version. The `sourcePath` field holds the same value for a
git driver version, but holds the folder on the server for a local one.
The Overview tab of the driver version shows the driver directory in a
"Driver directory" row after the "Source" row, and the Source cell of the
drivers list shows it after the repository and branch, as
`<repository> @ <branch> · drivers/infrahub`. A driver version loaded
from the repository root has no "Driver directory" row and no driver
directory in its Source cell.

Styrmin stores every way of writing the same folder in one form, so a
reload at the same commit returns the existing driver version:
`./drivers/infrahub/`, `drivers//infrahub` and `drivers/./infrahub` are
stored as `drivers/infrahub`. An empty value, `.` and `./` load from the
repository root, the same as a load without a driver directory.

#### Refused driver directories and error messages

Styrmin refuses these values before it clones the repository:

- an absolute path, such as `/etc` or `/drivers/infrahub`;
- a path with a `..` segment, such as `../other` or `drivers/../../etc`;
- a path with a backslash, such as `drivers\infrahub`;
- a path with `{` or `}`, such as `drivers/{{ name }}`;
- a value with a control character, such as a NUL character, a tab or a
  line break;
- a path longer than 255 characters once it is stored.

The error message names the value as you entered it, with control
characters written as escapes such as `\x00`, and the rule, for example:

```text
Driver directory '../other' is refused: it contains a '..' segment. Give a path relative to the repository root, such as 'drivers/infrahub'.
```

After the clone, and before it reads any file, Styrmin refuses the load
when:

- the driver directory is a symlink, or is inside a symlink, to a path
  outside the repository. The message names the part of the path that is
  the symlink;
- the driver directory's `driver.styrmin.yml`, `values.j2.yml` or
  `actions.py` is a symlink to a path outside the driver directory, even
  when that path is another folder of the repository. For a load from the
  repository root, the driver directory is the whole repository;
- the driver directory or one of these files cannot be followed, such as
  a symlink loop. The message names the path in the repository and the
  reason, such as `Too many levels of symbolic links`.

A symlink to a path inside the driver directory is accepted. These checks
also apply to loads from the repository root, for example:

```text
'values.j2.yml' in repository 'https://github.com/your-org/styrmin-drivers.git' (branch 'main', commit 0123456789abcdef0123456789abcdef01234567) is a symlink to a path outside the repository.
'drivers/infrahub/actions.py' in repository 'https://github.com/your-org/styrmin-drivers.git' (branch 'main', commit 0123456789abcdef0123456789abcdef01234567) is a symlink to a path outside driver directory 'drivers/infrahub'.
```

When the driver directory does not exist, is not a folder, or holds no
`driver.styrmin.yml`, the message names the driver directory, the
repository, the branch and the commit, for example:

```text
Driver directory 'drivers/missing' does not exist in repository 'https://github.com/your-org/styrmin-drivers.git' (branch 'main', commit 0123456789abcdef0123456789abcdef01234567).
No driver.styrmin.yml in driver directory 'drivers/infrahub' of repository 'https://github.com/your-org/styrmin-drivers.git' (branch 'main', commit 0123456789abcdef0123456789abcdef01234567).
```

Messages show every URL without the user info that follows `scheme://`,
such as `user:token@`. An address without a scheme, such as
`git@github.com:your-org/styrmin-drivers.git`, keeps its `git@`.

After these checks, Styrmin reads the driver specification. When it
declares actions but the driver directory has no `actions.py`, the load
is refused with the same message as a local-directory load with the
same gap, naming the path in the temporary clone:

```text
The driver specification file could not be found: [Errno 2] No such file or directory: '/tmp/.../drivers/infrahub/actions.py'
```

#### Actions run from the driver directory

<!-- The heading keeps the anchor that other pages link to. -->

The load reads `actions.py` from the driver directory and stores its
text with the driver version, together with the commit. The agent runs
the hooks from that text, so it does not clone the repository.
`actions.py` cannot import other files of the driver directory or of the
repository; put the code that an action needs into `actions.py`.

#### A new commit to the repository creates a new driver version

The provenance fingerprint of a git driver version is the commit SHA, and
a commit covers the whole repository, not only the driver directory. A
reload after any new commit to the branch
creates a new application driver version, even when the commit changed no
file in the driver directory. Deployments keep the driver version they are
bound to until they are upgraded. An upgrade resolves the driver version
again with the latest-wins rule, so it can bind a deployment to the new
driver version (see
[Selecting a driver version](#selecting-a-driver-version-when-deploying-or-upgrading)).

Two driver directories of one repository, loaded at the same commit, give
two driver versions, even when their drivers have the same name. Each
driver version runs the actions of its own driver directory. The deploy
form, the Upgrade dialog and the version picker of the driver page label
each one `<version>@<short commit> · <driver directory>`, and the search
of the version picker matches the driver directory.

Drivers with the same name are one application driver, whatever their
driver directory. The latest-wins rule that binds a deployment does not
consider the driver directory, so an upgrade with "Latest (auto)" can move
a deployment from `drivers/a` to `drivers/b` when `drivers/b` holds the
newest matching version. The Upgrade dialog warns about this while
"Latest (auto)" is selected and the driver's versions come from more than
one driver directory. To keep a deployment in one driver directory, give
each driver directory its own driver name in `metadata.name`, or pin the
driver version with `--driver-version-id` (see
[Selecting a driver version](#selecting-a-driver-version-when-deploying-or-upgrading)).

#### Private repositories

For a private GitHub repository, the Styrmin server needs a token with
read access. Set it when you install Styrmin, together with the settings
of the repository that Styrmin fetches the agent source code from:

```shell
# Token used to clone driver repositories
STYRMIN_DRIVER_TOKEN=<github-token>

# Token + branch + URL used to fetch the agent source code
STYRMIN_AGENT_SOURCE_TOKEN=<github-token>
STYRMIN_AGENT_SOURCE_BRANCH=develop
STYRMIN_AGENT_SOURCE_REPOSITORY=https://github.com/your-org/styrmin.git
```

In the Styrmin Helm chart, the server reads `STYRMIN_DRIVER_TOKEN` and
`STYRMIN_AGENT_SOURCE_TOKEN` from Kubernetes Secrets that the deployment
templates mount. Create the Secret in the `styrmin` namespace before you
run `helm upgrade --install`. `STYRMIN_AGENT_SOURCE_BRANCH` and
`STYRMIN_AGENT_SOURCE_REPOSITORY` are stored in a ConfigMap and are
usually set with Helm values (`styrmin.agentSource.repository` and
`styrmin.agentSource.branch`).

Then `uv run styrminctl drivers load-version` works with the private
repository without extra options, because the server holds the token.

A public repository needs no token. When `STYRMIN_DRIVER_TOKEN` is empty,
the default of the Helm chart, Styrmin loads the driver without
credentials. The token is used only when the server loads a driver: the
agent runs actions from the `actions.py` stored with the driver version
and never clones the repository.

### After loading

Browse the loaded drivers from the **Drivers** view in the UI, or query
the `applicationDrivers` field through the GraphQL API. A loaded version
does not change. To update a driver, load a new version and upgrade the
deployments that pin the old one.

The **Drivers** view has two layouts. Switch between them from the
toolbar:

- **Group by application**: one card per application driver, with its
  three newest **application driver versions**. When a driver has more
  versions, its card ends with a row `N older versions`, which opens the
  driver's detail page with every version. A driver with three or fewer
  loaded versions shows all of them and no such row. While a filter is
  active, the card lists every matching version, so a search shows all
  its matches.
- **Flat list**: one row per loaded version of every driver, newest
  first, with no limit.

On a driver's detail page, the version selector has a search field, so
you can find a version without scrolling. The count next to it is the
number of loaded versions.

The UI, the CLI, and the SDK show every driver version label as
`<version>@<short>`, where `<short>` is the first 7 hex characters of the
**provenance fingerprint**: the content hash for a local driver, the git
commit SHA for a git driver. Detail pages show the full 64-character
content hash (or 40-character SHA) with a copy button. The corresponding GraphQL fields on `ApplicationDriverVersion`
are `contentHash` (populated for `sourceType == "local"`) and
`sourceCommitSha` (populated for `sourceType == "git"`); exactly one is
non-null per row. The UI pickers add the driver directory to the
label of a version loaded from one, as in `1.0.0@0123456 · drivers/infrahub`.

### Warnings about spec.info values

A driver loads even when its `spec.info.icon` or a `spec.info.links`
entry is invalid. The load leaves that value out of the driver version
and returns one warning for it, which names the field and says why, for
example:

```text
Warning: spec.info.icon must be an absolute https URL, such as https://example.com/logo.svg (found 'xxxx'). The icon was not stored.
```

`drivers load-version` and `drivers load-local-version` print the
warnings after the success line, the Load driver drawer shows them in a
notification that stays until you close it, and the GraphQL load
mutations return them in `loadWarnings`. Styrmin does not store the
warnings: loading the same file again returns them again. To stop a
warning, fix or remove the value in `driver.styrmin.yml` and load the
driver again. See [Create a driver](./creating-a-driver.md) for the
accepted values.

A load that fails for another reason lists one line per invalid field,
for example `- spec.version: Field required`.

### Reloading a local driver while you iterate

You do **not** need to increase `spec.version` in `driver.styrmin.yml`
to record a change. Running `drivers load-local-version` again with the
same path:

- creates a new application driver version when the content of
  `driver.styrmin.yml`, the values template, or `actions.py` changed
  (the three files of the content hash);
- changes nothing when those three files are identical to the existing
  version: repeated loads create one row only;
- stores the text of `actions.py` on the existing version when that
  version was loaded without it.

Edits to other files in the driver directory (`README.md`, examples,
screenshots) do not change the fingerprint and never create a new
version.

After you edit `driver.styrmin.yml`, the values template or `actions.py`,
load the driver again and create or upgrade your deployments with the
new driver version. A driver version loaded before the edit keeps the
`actions.py` it stored, and its deployments keep running it. On the
`docker compose` dev stack, the server container mounts
`driver/examples/`, so the load reads your edit without an image build.
In a Helm install, the server reads the driver from its image: rebuild
the image and roll out the server before you load the driver again.

For a driver loaded from git, the fingerprint is the commit SHA at the
tip of the requested branch. Loading the same repository, branch,
commit, and driver directory twice changes nothing. Loading after a new
commit is pushed to the branch creates a new version.

The recorded commit is also the code that a deployment's actions run.
New commits on the driver's branch do not change what a deployment
runs: its actions keep running the commit shown in `sourceCommitSha`
until you load the new commit and upgrade the deployment onto it. Driver
versions loaded by an earlier Styrmin release keep following the branch tip
until a new commit is loaded.

See [`dev/guides/driver-iteration.md`](https://github.com/opsmill/styrmin/blob/develop/dev/guides/driver-iteration.md)
for the full workflow to develop and reload a driver.

### Selecting a driver version when deploying or upgrading

Several loaded driver versions can support the same application version
(their `supported_versions` specifiers overlap), for example after you
load a fixed build of a driver whose range did not change. Styrmin
selects the driver version that a deployment binds to with a
deterministic **latest-wins** rule:

1. The driver version with the highest *parseable* `spec.version` wins.
   Styrmin compares the strings as versions, so `"10"` is higher than
   `"9"`. A version string that cannot be parsed ranks below all others.
2. Between equal versions, including rebuilds of the same `version` with
   different fingerprints, the most recently loaded version wins.
3. If two versions are still equal, Styrmin compares their row IDs, so
   the order is always defined.

The rule applies when you first deploy and on **every upgrade**: an
upgrade always selects the driver version again. To move a deployment to
a newly loaded driver build, upgrade it to its *current* application
version:

```shell
# load the new build, then apply the same application version again
uv run styrminctl drivers load-version https://github.com/your-org/styrmin-drivers.git main
uv run styrminctl deployments update-version <deployment-id> 1.6.0
```

To skip the latest-wins rule and pin a build, pass its driver version
UUID. `deployments get` shows it as `Driver version ID`, and the
`applicationDriver.versions` GraphQL field returns it:

```shell
uv run styrminctl deployments update-version <deployment-id> 1.6.0 \
  --driver-version-id <uuid>

uv run styrminctl deployments create infrahub 1.6.0 my-env \
  --driver-version-id <uuid>
```

The pinned version must belong to the deployment's driver, and its
`supported_versions` must include the requested application version:
Styrmin rejects a move to another driver. The **Upgrade** dialog in the
UI offers the same choice with a driver version picker, set to
**Latest (auto)** by default. The pin applies to that call only: a later
upgrade without a pin selects the latest matching build again. The
latest-wins rule does not consider the driver directory: see
[A new commit to the repository creates a new driver version](#a-new-commit-to-the-repository-creates-a-new-driver-version)
for drivers with the same name in several driver directories.

### Where to put your own drivers

The Styrmin repository includes example drivers under
[`driver/examples/`](https://github.com/opsmill/styrmin/tree/develop/driver/examples)
(`generic-app`, `infrahub`, `infrahub-mcp`, `semaphore`, `slurpit`). Copy
one to start a new driver.

The `infrahub` example declares two services: `infrahub` (the Infrahub
API and web UI on port 8000) and `task-manager` (the Prefect UI on port
4200, with the Prefect API under `/api`). Both get a service-discovery
Service in the deployment's namespace, so other applications in the
environment reach them by short DNS name (`infrahub`, `task-manager`).
Both are also exposed through the environment's ingress. The driver's
`values.j2.yml` enables each chart's own Ingress and sets its hosts to
the FQDNs from the context:

- the Infrahub server on `{{ services.infrahub.primary_fqdn }}`, with
  `{{ services.infrahub.human_readable_fqdn }}` as an extra host (the
  chart's `extraHosts` entries take a `hostname` key);
- the Prefect UI on `{{ services['task-manager'].human_readable_fqdn }}`,
  the name of this one service, because `primary_fqdn` is the same for
  every service of a deployment.

The `infrahub-enterprise` example declares the same `task-manager`
service and Prefect UI ingress, because it runs the same
`prefect-server` subchart.

The Prefect UI is a single-page app: the browser calls the Prefect API
directly, at `PREFECT_UI_API_URL` (`http://localhost:4200/api` by
default). The driver therefore sets the subchart's
`server.uiConfig.prefectUiApiUrl` to the external API URL. The template
builds it from the same `human_readable_fqdn` and from
`instance.config.external_url_scheme` and `external_url_port`, the way
Styrmin builds the service URLs that users open. Without it, the UI
loads but reports "Can't connect to Server API at
`http://localhost:4200/api`".

The `infrahub-mcp` example gives AI agents access to an existing
Infrahub instance over the Model Context Protocol (MCP), in
token-passthrough authentication mode. Styrmin accepts any string as its
`infrahub_address` parameter and does **not** check that it is a URL, so
a wrong address causes an error only when an AI agent sends a query, not
when you deploy.

You can keep your own drivers in one of these places:

- **In the Styrmin repository**: put them under
  `driver/examples/<name>/`. The demo image includes every driver in that
  folder. Use this to try a driver on the local demo.
- **In a git repository of their own**: recommended for production. Each
  change is versioned and can be reviewed, and Styrmin pins each loaded
  version to a commit. One repository can hold several drivers, each in
  its own driver directory (see
  [Loading a driver from a driver directory](#loading-a-driver-from-a-driver-directory)).
- **In your own container image**: build an image `FROM` the Styrmin
  server image, copy your driver directories into `/styrmin/drivers/`,
  and run `load-local-version` with those paths. Run the server and the
  agent with that image, because the agent runs the driver's actions
  from the same paths.

See [Create a driver](./creating-a-driver.md) for how to write a
driver, and the
[driver overview in the main repository](https://github.com/opsmill/styrmin/blob/develop/driver/DRIVERS.md)
for the version-controlled description of the driver format.

### Next steps

- [**The context**](./context.md): the values that your driver
  templates and actions receive at runtime.
- [**Create a driver**](./creating-a-driver.md): write a new driver.
