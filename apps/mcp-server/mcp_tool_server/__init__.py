"""MCP tool server for the synthetic supplier directory.

The server owns its data and enforces its own authorization. It executes a
tool only when the request carries a grant signed by the platform and bound to
that tool, those arguments and one tenant. Listing tools requires no grant:
discovery is not authorization.
"""
