"""MCP server for VMware vCenter, built on pyVmomi and the vSphere REST API."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("vmware-vcenter-mcp")
except PackageNotFoundError:  # running from a source tree that isn't installed
    __version__ = "0.0.0"
