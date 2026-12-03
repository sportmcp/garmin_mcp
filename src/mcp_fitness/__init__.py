"""MCP Fitness: multi-user web front-end for the Garmin MCP server.

Everything here lives beside ``garmin_mcp`` and only imports from it, so the
upstream sources can be updated without merge conflicts.
"""

SITE_NAME = "MCP Fitness"

# Whole number, +1 on every commit (add the matching entry in changelog.py).
VERSION = 14
