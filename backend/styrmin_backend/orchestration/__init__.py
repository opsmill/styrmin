"""How Styrmin runs work outside a request, with Stafett (specs/035-stafett-orchestration, ADR-097).

- :mod:`.tasks` declares every task: those that the server executes and the
  agent operations that the agent executes.
- :mod:`.starter` starts a workflow in the transaction of a request.
- :mod:`.dispatch` runs an agent operation as a child of a workflow and waits for it.
- :mod:`.hooks` executes the primitives of a driver hook that change the deployment.
- :mod:`.settle` ends what a workflow left open after it was cancelled or lost.
- :mod:`.server` connects Stafett to the database and to the API application.
"""
