"""The error of a failed read of an environment's services (#503).

The server builds an operation's context when the change is requested, so the
context does not list the services of a deployment requested after that. The
alias step reads them again with the agent client.
"""

from __future__ import annotations


class EnvironmentServicesReadError(Exception):
    """The server's list of an environment's services could not be read."""
