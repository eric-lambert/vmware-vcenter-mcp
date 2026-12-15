# vmware-vcenter-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI agent read and manage a VMware
vCenter (vSphere 8.0.3) environment. It uses [pyVmomi](https://github.com/vmware/pyvmomi) for most
of the vSphere API, and the vSphere REST API only where pyVmomi can't help (tags, content libraries).

It is built for homelabs first. Best practices are recommended in the logs and in this README, but
never enforced.

> **Status: early development (0.x).** Expect breaking changes between minor versions. See [Roadmap](#roadmap).

## Safety model

| Mode | What the agent can do |
| --- | --- |
| `read-only` (default) | Only tools that never change vCenter are exposed. Write tools don't exist for the agent. |
| `read-write` | Write tools are exposed too. **Destructive** tools (delete, power off, revert) refuse to run unless called with `confirm=true`, and return a description of what they would do instead. |

Start in read-only mode while you get to know the agent, then switch with `VCENTER_MCP_MODE=read-write`.

Every tool also carries MCP annotations (`readOnlyHint`, `destructiveHint`), so clients that support
them can ask you before running a risky call.

## Install

Requires Python 3.12 or newer (tested on 3.12 to 3.14).

```bash
# with uv (recommended)
uv tool install git+https://github.com/eric-lambert/vmware-vcenter-mcp

# or with pip
pip install git+https://github.com/eric-lambert/vmware-vcenter-mcp
```

## Configure

All settings come from environment variables.

| Variable | Default | Meaning |
| --- | --- | --- |
| `VCENTER_HOST` | (required) | vCenter host name or IP |
| `VCENTER_USER` | (required) | e.g. `svc-mcp@vsphere.local` |
| `VCENTER_PASSWORD` | (required*) | password for that user |
| `VCENTER_PASSWORD_FILE` | (none) | *or* a file holding the password (Docker/systemd secrets); used when `VCENTER_PASSWORD` is unset |
| `VCENTER_PORT` | `443` | HTTPS port |
| `VCENTER_VERIFY_SSL` | `true` | `false` accepts any certificate (lab shortcut, logs a warning) |
| `VCENTER_CA_BUNDLE` | (none) | path to a PEM file with your vCenter root CA |
| `VCENTER_MCP_MODE` | `read-only` | `read-only` or `read-write` |
| `VCENTER_TIMEOUT` | `60` | seconds before a vCenter call times out |
| `VCENTER_TASK_TIMEOUT` | `600` | seconds a write tool waits for its vCenter task; after that it returns the task ID to check with `get_task` |
| `VCENTER_MCP_HTTP_HOST` | `127.0.0.1` | HTTP mode: address to listen on |
| `VCENTER_MCP_HTTP_PORT` | `8000` | HTTP mode: port |
| `VCENTER_MCP_HTTP_TOKEN` | (none) | HTTP mode: clients must send `Authorization: Bearer <token>` |
| `VCENTER_MCP_HTTP_TOKEN_FILE` | (none) | HTTP mode: *or* a file holding the token |

### Recommended practices (not enforced)

* **Use a dedicated service account** with a custom role that has only the privileges you want the
  agent to have, rather than `administrator@vsphere.local`. A read-only vCenter role plus
  `VCENTER_MCP_MODE=read-only` gives you two layers of protection.
* **Keep certificate checks on.** Download your vCenter root CA from
  `https://<vcenter>/certs/download.zip`, unzip it, and point `VCENTER_CA_BUNDLE` at the `.0`/`.crt`
  file (as PEM). `VCENTER_VERIFY_SSL=false` works, but lets anyone on the network path capture your
  credentials.
* **Suggested privileges for a custom role.** Read-only mode needs only the built-in *Read-only*
  role. For read-write, start from *Read-only* and add what you want the agent to do, for example
  *Virtual machine > Interaction* (power, console), *Snapshot management*, *Configuration*,
  *Inventory*, *Provisioning* (clone, templates), *Resource > Migrate*, *Host > Configuration >
  Maintenance / Network configuration*, and *vSphere Tagging*. Anything you leave out simply fails
  with a clear permission error.
* **Don't put the password in a file you commit.** Your MCP client's config usually lives outside
  any repo; keep it that way.

## Check your setup

```bash
VCENTER_HOST=vcenter.lab.local VCENTER_USER=svc-mcp@vsphere.local VCENTER_PASSWORD=... \
  vmware-vcenter-mcp --self-test
```

This runs every read tool once against your vCenter, always in read-only mode, and prints one
PASS/FAIL line per tool.

## Use with an MCP client (stdio)

Most clients (Claude Desktop, Claude Code, and others) start the server for you. Example config:

```json
{
  "mcpServers": {
    "vcenter": {
      "command": "vmware-vcenter-mcp",
      "env": {
        "VCENTER_HOST": "vcenter.lab.local",
        "VCENTER_USER": "svc-mcp@vsphere.local",
        "VCENTER_PASSWORD": "change-me",
        "VCENTER_CA_BUNDLE": "/path/to/vcenter-root-ca.pem",
        "VCENTER_MCP_MODE": "read-only"
      }
    }
  }
}
```

With Claude Code: `claude mcp add vcenter -e VCENTER_HOST=... -e VCENTER_USER=... -e VCENTER_PASSWORD=... -- vmware-vcenter-mcp`

## Run as an HTTP service (Linux VM, Docker)

Instead of letting each client start its own copy over stdio, you can run one long-lived server and
point clients at `http://<host>:8000/mcp` (MCP streamable HTTP).

```bash
export VCENTER_MCP_HTTP_TOKEN=$(openssl rand -hex 32)   # share this with your MCP clients
vmware-vcenter-mcp --transport streamable-http --host 0.0.0.0 --port 8000
```

* With a token set, every request except `GET /healthz` needs `Authorization: Bearer <token>`.
* Without a token the server still starts (homelab), but logs a warning: anyone who can reach the
  port can use your vCenter credentials. Keep it on `127.0.0.1` in that case.
* The server speaks plain HTTP. **Recommended:** put it behind a TLS reverse proxy (Caddy, nginx,
  Traefik) if traffic leaves the machine, so the token isn't sent in clear text.

Client config (Claude Code):

```bash
claude mcp add --transport http vcenter http://mcp-vm.lab.local:8000/mcp \
  --header "Authorization: Bearer <token>"
```

### systemd

```bash
sudo useradd --system --home /opt/vmware-vcenter-mcp --shell /usr/sbin/nologin vcenter-mcp
sudo uv tool install --tool-dir /opt/vmware-vcenter-mcp/tools --tool-bin-dir /usr/local/bin \
  git+https://github.com/eric-lambert/vmware-vcenter-mcp
# systemd reads the env file as root, so it can stay root-only
sudo install -D -m 600 deploy/vcenter.env.example /etc/vmware-vcenter-mcp/vcenter.env
sudoedit /etc/vmware-vcenter-mcp/vcenter.env
sudo cp deploy/vmware-vcenter-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now vmware-vcenter-mcp
journalctl -u vmware-vcenter-mcp -f
```

### Docker

```bash
docker build -t vmware-vcenter-mcp .
cp deploy/vcenter.env.example vcenter.env && chmod 600 vcenter.env   # then edit it
docker run -d --name vcenter-mcp --restart unless-stopped -p 8000:8000 --env-file vcenter.env vmware-vcenter-mcp
```

The image runs as a non-root user, listens on `0.0.0.0:8000` inside the container, and has a health
check on `/healthz`. To keep the password out of the env file, mount it as a file and set
`VCENTER_PASSWORD_FILE` (same for `VCENTER_MCP_HTTP_TOKEN_FILE`).

## Tools

All tools take objects by **name or managed object ID** (`vm-42`, `host-12`, `domain-c8`). If a name
matches several objects, the tool says so and lists their IDs.

### Read tools (always available)

| Tool | What it does |
| --- | --- |
| `get_vcenter_info` | vCenter version/build, logged-in user, and the server's mode |
| `list_datacenters` | datacenters |
| `list_clusters` | clusters with host count, capacity, HA and DRS state |
| `get_cluster` | one cluster: hosts, usage, HA and DRS settings |
| `list_hosts` | hosts with state, maintenance mode, version, CPU/memory use, VM count |
| `get_host` | one host: hardware, use, datastores, networks, VMs |
| `get_host_networking` | a host's standard vSwitches, port groups and VLANs, physical NICs, VMkernel adapters |
| `list_vms` | VMs, filterable by name, cluster, host and power state |
| `list_templates` | VM templates |
| `get_vm` | one VM: hardware, disks, NICs, guest OS and IPs, Tools, host, snapshots, usage |
| `list_vm_snapshots` | a VM's snapshot tree, flattened, with the current one marked |
| `list_datastores` | datastores with type, capacity and free space |
| `list_networks` | standard and distributed port groups |
| `list_resource_pools` | resource pools with reservations, limits and shares |
| `list_recent_tasks` | recent tasks, optionally for one object |
| `list_events` | events, optionally for one object, time window, or warnings/errors only |
| `list_triggered_alarms` | alarms currently triggered |
| `get_performance` | real-time CPU, memory, disk and network stats for a VM or host |
| `list_tag_categories` | tag categories (REST API) |
| `list_tags` | tags, optionally in one category (REST API) |
| `get_object_tags` | tags on one object (REST API) |
| `list_tagged_objects` | objects carrying a tag (REST API) |
| `get_task` | status of one vCenter task, e.g. a long clone a write tool handed back |

### Write tools (read-write mode only)

| Tool | What it does |
| --- | --- |
| `power_on_vm` | power on a VM |
| `create_vm_snapshot` | take a snapshot (optionally with memory or quiesced) |
| `clone_vm` | clone a VM, or deploy a new VM from a template, with optional guest customization |
| `rename_vm` | rename a VM or template |
| `convert_vm_to_template` / `convert_template_to_vm` | switch between VM and template |
| `migrate_vm` | vMotion and/or Storage vMotion to another host, cluster, datastore or pool |
| `reconfigure_vm` | change CPU count, cores per socket, memory, notes |
| `add_vm_disk` / `extend_vm_disk` | add a disk, or grow one |
| `add_vm_nic` | add a network adapter on a port group |
| `exit_maintenance_mode` | take a host out of maintenance mode |
| `add_port_group` | add a standard port group with a VLAN, on one host or every host in a cluster |
| `create_tag_category` / `create_tag` | create tag categories and tags |
| `attach_tag` / `detach_tag` | tag or untag an object |

### Destructive tools (read-write mode, and only with `confirm=true`)

Called without `confirm=true`, these change nothing and describe what they would do.

| Tool | What it does |
| --- | --- |
| `power_off_vm` | clean guest shutdown, or hard power off with `graceful=false` |
| `restart_vm` | guest reboot, or hard reset with `graceful=false` |
| `suspend_vm` | suspend a running VM |
| `revert_vm_snapshot` | go back to a snapshot, losing later changes |
| `delete_vm_snapshot` / `delete_all_vm_snapshots` | remove snapshots |
| `delete_vm` | delete a powered-off VM or template and its files |
| `remove_vm_disk` | detach a disk, optionally deleting its file |
| `set_vm_nic_network` / `remove_vm_nic` | move a network adapter to another port group, or remove it |
| `enter_maintenance_mode` | put a host in maintenance mode (DRS migrates its VMs) |
| `set_port_group_vlan` / `remove_port_group` | change a standard port group's VLAN, or remove it |
| `delete_tag` / `delete_tag_category` | delete tags or categories |

## Development

```bash
uv sync
uv run pytest            # unit tests; vcsim tests are skipped unless vcsim is available
uv run ruff check .
```

Integration tests run against [vcsim](https://github.com/vmware/govmomi/tree/main/vcsim), the
vCenter simulator from govmomi, so they never touch a real vCenter. Download `vcsim` from the
[govmomi releases](https://github.com/vmware/govmomi/releases), put it on your `PATH` (or set
`VCSIM_BIN`), and run `uv run pytest`.

### Adding a tool

Tools live in `src/vmware_vcenter_mcp/tools/`, one module per vSphere area. Register each with an
access level:

```python
@tool(Access.DESTRUCTIVE, title="Delete VM")
def delete_vm(vm: str, confirm: bool = False) -> dict:
    """Delete a VM and its disks."""
    target = find_vm(vm)
    require_confirmation(confirm, f"permanently delete VM {target.name} and its disks")
    ...
```

Destructive tools must take `confirm: bool = False` (registration fails otherwise) and call
`require_confirmation` before changing anything.

## Roadmap

1. **Foundation**: packaging, connection layer, read-only mode and confirmations, stdio, vcsim tests. *(done)*
2. **Read tools**: inventory (datacenters, clusters, hosts, VMs, datastores, port groups), VM and
   host details, tasks, events, alarms, performance, tags. *(done)*
3. **Write tools**: power, snapshots, clone/deploy from template, reconfigure, vMotion, maintenance
   mode, standard-switch port groups, tag assignment. *(done)*
4. **Publish**: HTTP with token auth, systemd unit and Dockerfile, PyPI release workflow. *(done;
   first PyPI release when the repository goes public)*

## Releasing (maintainers)

1. One-time: on PyPI, add a [trusted publisher](https://docs.pypi.org/trusted-publishers/) for this
   repository, workflow `release.yml`, environment `pypi`. Create the `pypi` environment in the
   GitHub repository settings.
2. Bump `version` in `pyproject.toml`, merge, then tag: `git tag v0.1.0 && git push origin v0.1.0`.
   The workflow checks the tag matches the version, builds, and publishes.

## License

Apache-2.0. See [LICENSE](LICENSE). Not affiliated with or endorsed by VMware or Broadcom.
